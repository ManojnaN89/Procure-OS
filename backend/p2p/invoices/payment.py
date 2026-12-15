"""Booking an approved invoice and what is payable on it (2.1, 12.5, 12.8).

An invoice is booked when it becomes approved for payment: its due date follows the payment terms and the small-supplier
rule (DF-30), the working day a run must pay it by comes from the payment calendar, what is left of a settled advance on
its order is taken off, and the tax to hold back is proposed per section (invoices/tds.py). What is paid is the total less
the tax confirmed, the notes against it, the advance and the early-payment discount, plus interest to a small supplier
when it is paid late.

The run, settlement, advance and note services live beside this module (invoices/runs.py, settlement.py, advances.py,
notes.py).
"""

import logging
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time
from decimal import Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.approvals import budget_ledger
from p2p.formulas import budget as budget_rules
from p2p.formulas import matching
from p2p.formulas import payment as rules
from p2p.formulas.calendar import IST, business_today
from p2p.platform import notifications, reference

log = logging.getLogger(__name__)
D = Decimal


def _setting(db: Session, key: str, default: str) -> str:
    for table in ("org_setting", "app_setting"):
        value = db.execute(text(f"select value from {table} where key = :k"), {"k": key}).scalar()  # noqa: S608
        if value not in (None, ""):
            return str(value)
    return default


def msme_limits(db: Session) -> rules.MsmeLimits:
    """The MSMED Act day limits as the company has them (settings), else the statute's figures."""
    default = rules.MsmeLimits()
    return rules.MsmeLimits(
        int(_setting(db, "msme_max_days", str(default.max_days))),
        int(_setting(db, "msme_no_agreement_days", str(default.no_agreement_days))),
    )


def _terms(db: Session, code: str | None) -> dict[str, Any] | None:
    row = (
        db.execute(
            text("select days, baseline, advance_pct, discount_pct, discount_days from payment_terms where code = :c"),
            {"c": code},
        )
        .mappings()
        .first()
    )
    return dict(row) if row else None


def terms_code(db: Session, invoice_no: str, supplier_terms: str | None) -> str | None:
    """The payment terms an invoice is due by: those of the order it bills (the ones the supplier accepted; the first
    line's order if it bills several), else the supplier master's, as for a bill without an order."""
    on_order = db.execute(
        text(
            "select po.payment_terms_code from invoice_line il join po on po.no = il.po_no "
            "where il.invoice_no = :n and po.payment_terms_code is not null order by il.line_no limit 1"
        ),
        {"n": invoice_no},
    ).scalar()
    return str(on_order) if on_order else supplier_terms


# ---- booking ----------------------------------------------------------------------------------


def accepted_on(db: Session, invoice: dict[str, Any]) -> date:
    """The day the goods were accepted (or the service confirmed) for this invoice: per line, the day the order line's
    acceptances first covered what earlier invoices took plus this line, so an invoice that came before the goods is
    accepted when they were; the latest of its lines. A bill without an order is accepted when its authoriser says the
    supply was received."""
    if invoice.get("kind") == "non_po":
        return invoice["authorised_on"] or invoice["received_on"]  # type: ignore[no-any-return]
    days: list[date] = []
    taken: dict[tuple[str, int], Decimal] = {}
    for po_no, line_no, qty in db.execute(
        text(
            "select po_no, po_line_no, qty from invoice_line where invoice_no = :n and po_no is not null order by line_no"
        ),
        {"n": invoice["no"]},
    ):
        key = (str(po_no), int(line_no))
        if key not in taken:
            taken[key] = _invoiced_before(db, invoice, key)
        accepted = [
            (r[0], D(r[1]))
            for r in db.execute(
                text(
                    "select g.accepted_on, l.qty_accepted from goods_receipt g join gr_line l on l.gr_no = g.no "
                    "where l.po_no = :p and l.po_line_no = :l and g.status <> 'reversed' and g.accepted_on is not null "
                    "and l.qty_accepted is not null union all select accepted_on, qty_accepted from service_entry "
                    "where po_no = :p and po_line_no = :l and status <> 'reversed'"
                ),
                {"p": key[0], "l": key[1]},
            )
        ]
        day = rules.covered_on(accepted, taken[key], D(qty)) or max((d for d, _ in accepted), default=None)
        if day is not None:
            days.append(day)
        taken[key] += D(qty)
    return max(days, default=invoice["received_on"])


def _invoiced_before(db: Session, invoice: dict[str, Any], key: tuple[str, int]) -> Decimal:
    """What booked invoices taken in before this one invoiced on an order line."""
    return D(
        db.execute(
            text(
                "select coalesce(sum(l.qty), 0) from invoice_line l join invoice i on i.no = l.invoice_no "
                "where l.po_no = :p and l.po_line_no = :l and i.type = 'invoice' and i.status = any(:st) "
                "and (i.received_on, i.no) < (:d, :n)"
            ),
            {
                "p": key[0],
                "l": key[1],
                "st": ["approved", "part_paid", "paid"],
                "d": invoice["received_on"],
                "n": invoice["no"],
            },
        ).scalar_one()
    )


def _use_advances(db: Session, inv: dict[str, Any]) -> tuple[Decimal, Decimal]:
    """Take what is left of the advances **settled** on the invoice's orders (before the invoice arrived) off it."""
    used_g = used_t = D(0)
    pos = [
        r[0]
        for r in db.execute(
            text("select distinct po_no from invoice_line where invoice_no = :n order by 1"), {"n": inv["no"]}
        )
    ]
    for po_no in pos:
        for adv in (
            db.execute(
                text(
                    "select a.* from advance a join payment p on p.no = a.payment_no where a.po_no = :p "
                    "and p.status = 'settled' and a.settled_on is not null and a.settled_on <= :d "
                    "and a.gross > a.used_gross order by a.settled_on, a.payment_no for update"
                ),
                {"p": po_no, "d": inv["received_on"]},
            )
            .mappings()
            .all()
        ):
            g, t = rules.advance_use(
                D(adv["gross"]) - D(adv["used_gross"]),
                D(adv["taxable"]) - D(adv["used_taxable"]),
                D(inv["total"]) - used_g,
                D(inv["taxable"]) - used_t,
            )
            if g <= 0:
                continue
            db.execute(
                text(
                    "update advance set used_gross = used_gross + :g, used_taxable = used_taxable + :t where payment_no = :p"
                ),
                {"g": g, "t": t, "p": adv["payment_no"]},
            )
            db.execute(
                text(
                    "insert into advance_adjustment (advance_payment_no, invoice_no, amount, taxable) values (:p, :i, :g, :t) "
                    "on conflict (advance_payment_no, invoice_no) do update set amount = advance_adjustment.amount + :g, "
                    "taxable = advance_adjustment.taxable + :t"
                ),
                {"p": adv["payment_no"], "i": inv["no"], "g": g, "t": t},
            )
            used_g += g
            used_t += t
    return used_g, used_t


def _booked_on(db: Session, event: date) -> date:
    """The day a document is booked: today, unless its own month is locked; then the first open month after it keeps the
    event month on the document while its voucher goes to the open one (R7.4)."""
    today = business_today()
    locked = budget_ledger.locked_periods(db)
    event_period = f"{event.year}-{event.month:02d}"
    if event_period in locked:
        target = budget_rules.post_period(event_period, locked, f"{today.year}-{today.month:02d}")
        if target != f"{today.year}-{today.month:02d}":
            return date(int(target[:4]), int(target[5:]), 1)
    return today


def _invoice_due(
    inv: dict[str, Any], sup: dict[str, Any], terms: dict[str, Any] | None, accepted: date, limits: rules.MsmeLimits
) -> date:
    return rules.due_date(
        baseline=terms["baseline"] if terms else "invoice_date",
        days=int(terms["days"]) if terms else 30,
        invoice_date=inv["invoice_date"],
        accepted_on=accepted,
        msme_category=sup["msme_category"],
        msme_agreement=bool(sup["msme_agreement"]),
        agreed_days=sup["agreed_payment_days"],
        limits=limits,
    )


def automatic_candidates(db: Session, on: date, through: date) -> list[dict[str, Any]]:
    """Invoices due by the cutoff, including unbooked bills for the record of what was held back."""
    calendar = reference.company_calendar(db)
    limits = msme_limits(db)
    rows = (
        db.execute(
            text(
                "select i.*, s.msme_category, s.msme_agreement, s.agreed_payment_days, s.payment_terms_code, "
                "exists (select 1 from match_result m where m.invoice_no = i.no and m.result = 'blocked' "
                "and m.resolved_at is null and :price = any(coalesce(m.reasons, array[m.reason_codes]))) as price_block "
                "from invoice i join supplier s on s.code = i.supplier_code "
                "where i.type = 'invoice' and i.status not in ('paid', 'cancelled') and i.received_on <= :on "
                "and (coalesce(i.pay_by, i.due_date) is null or coalesce(i.pay_by, i.due_date) <= :through) "
                "order by i.no for update of i"
            ),
            {"on": on, "through": through, "price": matching.PRICE},
        )
        .mappings()
        .all()
    )
    candidates: list[dict[str, Any]] = []
    for row in rows:
        inv = dict(row)
        small = inv["msme_category"] in rules.MSME_CATEGORIES
        pay_by = inv["pay_by"] or inv["due_date"]
        deadline = None
        if small or pay_by is None:
            accepted = accepted_on(db, inv)
            if small:
                deadline = rules.msme_deadline(
                    accepted, bool(inv["msme_agreement"]), inv["agreed_payment_days"], limits
                )
            if pay_by is None:
                terms = _terms(db, terms_code(db, inv["no"], inv["payment_terms_code"]))
                due = _invoice_due(inv, inv, terms, accepted, limits)
                pay_by = rules.pay_by(due, calendar)
        if pay_by <= through:
            candidates.append({**inv, "pay_by": pay_by, "msme_deadline": deadline})
    return sorted(
        candidates, key=lambda row: rules.payment_run_priority(row["pay_by"], row["msme_deadline"], row["no"])
    )


def invoice_due(db: Session, invoice: dict[str, Any], limits: rules.MsmeLimits) -> date:
    """The terms-based due date, including for an invoice awaiting resolution of a hold."""
    terms = _terms(db, terms_code(db, invoice["no"], invoice["payment_terms_code"]))
    return _invoice_due(invoice, invoice, terms, accepted_on(db, invoice), limits)


def book_invoice(db: Session, no: str) -> None:
    """Work out the due date and pay-by day, take off any settled advance, and propose the tax to hold back, once."""
    inv = db.execute(text("select * from invoice where no = :n for update"), {"n": no}).mappings().one()
    if inv["type"] != "invoice" or inv["booked_at"] is not None:
        return
    sup = db.execute(text("select * from supplier where code = :c"), {"c": inv["supplier_code"]}).mappings().one()
    terms = _terms(db, terms_code(db, no, sup["payment_terms_code"]))
    due = _invoice_due(dict(inv), dict(sup), terms, accepted_on(db, dict(inv)), msme_limits(db))
    used_g, used_t = _use_advances(db, dict(inv))
    booked_on = _booked_on(db, inv["invoice_date"])
    booked_at = datetime.combine(booked_on, time(12, 0), tzinfo=IST).astimezone(UTC)
    db.execute(
        text(
            "update invoice set due_date = :d, pay_by = :p, advance_used = :g, advance_taxable_used = :x, "
            "booked_at = :b where no = :n"
        ),
        {
            "d": due,
            "p": rules.pay_by(due, reference.company_calendar(db)),
            "g": used_g,
            "x": used_t,
            "b": booked_at,
            "n": no,
        },
    )
    from p2p.invoices import tds  # noqa: PLC0415 - tds builds on this module

    tds.propose(db, no)
    from p2p.invoices import price_measures  # noqa: PLC0415 - the measures read what booking just wrote

    price_measures.record(db, booked_on, commit=False, only_invoice=no)


# ---- what is payable --------------------------------------------------------------------------


@dataclass
class Payable:
    invoice_no: str
    total: Decimal
    tds: Decimal
    credit: Decimal
    interest: Decimal
    due: date | None
    credit_notes: list[str] = field(default_factory=list)
    advance: Decimal = D(0)  # what was already paid in advance on the order
    discount: Decimal = D(0)  # the cash discount for paying early
    window_end: date | None = None  # the last day the discount is earned
    msme: bool = False

    @property
    def net(self) -> Decimal:
        return max(self.total - self.tds - self.credit - self.advance - self.discount, D(0))


def bank_rates(db: Session) -> list[tuple[date, Decimal]]:
    return [(r[0], D(r[1])) for r in db.execute(text("select effective_from, rate_pct from ref_rbi_bank_rate"))]


def _notes(db: Session, supplier: str, linked_to: set[str], *, owed_to_us: bool) -> list[tuple[str, Decimal]]:
    """The supplier's approved notes still to use, those linked to an invoice in the payment first, then the rest,
    oldest first, each with what is left of it: the ones that take money off (a credit note, our debit note) or the
    ones that add to it (the supplier's own debit note)."""
    rows = db.execute(
        text(
            "select no, total - offset_used as left, case when ref_invoice_no = any(:linked) then 0 else 1 end as later "
            "from invoice where supplier_code = :s and type in ('credit_note', 'debit_note') "
            "and (type = 'credit_note' or issuer = 'company') = :ours "
            "and status = 'approved' and total - offset_used > 0 order by later, invoice_date, no"
        ),
        {"s": supplier, "linked": list(linked_to) or [""], "ours": owed_to_us},
    ).all()
    return [(str(r[0]), D(r[1])) for r in rows]


def _approved_notes(db: Session, supplier: str, linked_to: set[str]) -> list[tuple[str, Decimal]]:
    """The notes that take money off what is paid: the supplier's credit notes and our debit notes."""
    return _notes(db, supplier, linked_to, owed_to_us=True)


def supplier_debits(db: Session, supplier: str, linked_to: set[str]) -> list[tuple[str, Decimal]]:
    """The supplier's own approved debit notes still to pay: they add to what is paid, in full, like an invoice."""
    return _notes(db, supplier, linked_to, owed_to_us=False)


def payable(db: Session, no: str, on: date, *, preview_tds: bool = False) -> Payable:
    """What is paid for an invoice on a date: its total less the confirmed tax, the notes used against it, the advance
    already settled on its order and the early-payment discount if it is earned; plus interest when a micro or small
    supplier is paid after the MSMED Act's deadline counted from acceptance (paid on top, as its own amount)."""
    inv = db.execute(text("select * from invoice where no = :n"), {"n": no}).mappings().one()
    sup = (
        db.execute(
            text(
                "select msme_category, msme_agreement, agreed_payment_days, payment_terms_code, pan_status "
                "from supplier where code = :c"
            ),
            {"c": inv["supplier_code"]},
        )
        .mappings()
        .one()
    )
    interest = D(0)
    rates = bank_rates(db)
    if sup["msme_category"] in rules.MSME_CATEGORIES and rates:
        # The Act's clock runs from acceptance: the days agreed in writing (never more than 45), or 15 without an
        # agreement. The terms' due date may be earlier; paying by the statutory deadline is not a late payment.
        deadline = rules.msme_deadline(
            accepted_on(db, dict(inv)), bool(sup["msme_agreement"]), sup["agreed_payment_days"], msme_limits(db)
        )
        interest = rules.msme_interest(D(inv["total"]), deadline, on, rates)
    discount, window_end = D(0), None
    terms = _terms(db, sup["payment_terms_code"])
    if terms and terms["discount_pct"] and _setting(db, "payment_take_discounts", "true") == "true":
        baseline = inv["invoice_date"] if terms["baseline"] == "invoice_date" else accepted_on(db, dict(inv))
        days = int(terms["discount_days"] or 0)
        pct = D(terms["discount_pct"])
        discount = rules.early_discount(D(inv["taxable"]) - D(inv["advance_taxable_used"]), pct, days, baseline, on)
        window_end = rules.discount_window_end(baseline, days) if pct > 0 and days > 0 else None
    # the notes an earlier run already used on this invoice are behind offset_used; only the rest can be used now
    notes = _approved_notes(db, inv["supplier_code"], {no})
    withholding = D(inv["tds_amount"])
    if preview_tds:
        withholding += D(
            db.execute(
                text("select coalesce(sum(amount), 0) from tds_entry where invoice_no = :n and status = 'proposed'"),
                {"n": no},
            ).scalar_one()
        )
    cash = max(D(inv["total"]) - withholding - D(inv["advance_used"]) - discount, D(0))
    used, left = rules.offset(cash, notes)
    credit = sum((amount for _, amount in used), D(0))
    return Payable(
        no, D(inv["total"]), withholding, credit, interest, inv["due_date"],
        [ref for ref, _ in used], D(inv["advance_used"]), discount, window_end,
        sup["msme_category"] in rules.MSME_CATEGORIES,
    )  # fmt: skip


# ---- closing a paid case ----------------------------------------------------------------------


def _login_of(db: Session, tenant: str, org_code: str | None) -> int | None:
    return notifications.login_of(db, tenant, org_code)


def notify_closed(db: Session, tenant: str | None, po_no: str) -> None:
    """Tell the person who asked for the goods, and the buyer, that the order is paid and closed: once each per order."""
    if not tenant:
        return
    try:
        already = {
            int(r[0])
            for r in db.execute(
                text("select user_id from notification where title = :t and user_id is not null"),
                {"t": f"Order {po_no} is paid and closed"},
            )
        }
        people = [
            r[0]
            for r in db.execute(
                text(
                    "select distinct r.requester from po_line l join request r on r.no = l.request_no "
                    "where l.po_no = :p and r.requester is not null"
                ),
                {"p": po_no},
            )
        ]
        buyer = db.execute(text("select buyer from po where no = :p"), {"p": po_no}).scalar()
        supplier = db.execute(
            text(
                "select coalesce(s.trade_name, s.legal_name) from po join supplier s on s.code = po.supplier_code where po.no = :p"
            ),
            {"p": po_no},
        ).scalar()
        told: set[int] = set(already)
        for code in [*people, buyer]:
            uid = _login_of(db, tenant, code)
            if uid is None or uid in told:
                continue
            told.add(uid)
            notifications.notify(
                db,
                tenant,
                uid,
                "order_paid",
                f"Order {po_no} is paid and closed",
                f"{supplier or 'The supplier'} has been paid for order {po_no}. Nothing more is expected on it.",
                link=f"#/purchase-orders/{po_no}",
                email=False,
            )
    except Exception:  # noqa: BLE001 - a notification must never undo or hide a payment
        db.rollback()
        log.warning("could not notify about the closing of %s", po_no, exc_info=True)
