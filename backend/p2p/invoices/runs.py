"""Payment runs: what is due, one live run per item, the approver the rule names, the code, and the bank file (2.2, 2.7).

A run is planned by Finance or proposed by the system for Finance to review. The items are taken under a transaction
lock, so two runs at once never take the same
invoice or advance. The approval rule for a `payment_run` of the run's total names the people who decide it, in order;
each of them needs the one-time code the setting asks for. Segregation of duties (owner, 12 Dec; the pairs and their
modes are `sod_rule`): an item is paid when at least one signer holds none of its duties (requester, order maker or
approver, receiver, service confirmer, invoice approver, advance requester, whoever entered the supplier's bank change)
and no signer holds one its rule blocks. When no signer is free of an item, the co-signer of `payment_run_cosign` joins
the run; failing that the item is left out with the reason and a task. Every check runs again at each approval step and
at the file: a run may shrink, never grow.
"""

import csv
import hashlib
import io
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.approvals import rules as approval_rules
from p2p.approvals.workflow import name_of, org_code_of
from p2p.formulas import payment as rules
from p2p.formulas.calendar import business_today
from p2p.formulas.money import format_inr
from p2p.formulas.words import count
from p2p.invoices import payment
from p2p.invoices.service import InvoiceError
from p2p.platform import (
    audit,
    input_policy,
    notifications,
    numbering,
    otp,
    permissions,
    proposals,
    reference,
    settings,
    sod_rules,
    tasks,
)
from p2p.platform.sod import Actor, user

D = Decimal
IST = ZoneInfo("Asia/Kolkata")
OPEN_RUN = ("proposed", "approved", "file_generated")
ADVANCE_OPEN = ("requested", "approved", "in_run", "paid", "recovering")
FILE_HEADER = ["payment_no", "beneficiary", "account_no", "ifsc", "amount", "mode", "reference"]
BANK_CHANGE_HELD = "Bank account change waiting for its check"
BANK_NOT_VERIFIED = "bank account not verified"
PAYER_WORDS = "segregation of duties: {who} approved this run"
AUTOMATIC = Actor("service", "automatic_payment_run")
REVIEW_TITLE = "Review the payment run proposed today"
COSIGN = "payment_run_cosign"  # the approval rule of who also signs when no signer is free of an item's duties


class NothingDue(InvoiceError):
    pass


def _bad_date_words(db: Session, day: date) -> str:
    holiday = db.execute(
        text("select name from ref_holiday where holiday_date = :d and kind = 'closed' order by scope limit 1"),
        {"d": day},
    ).scalar()
    return f"the bank is closed on {day:%d %b %Y}" + (f" ({holiday})" if holiday else "")


def check_run_date(db: Session, run_date: date) -> None:
    """A run is dated on a working day of the payment calendar, today or later (12.2.5)."""
    today = business_today()
    if run_date < today:
        raise InvoiceError("a run cannot be dated in the past")
    calendar = reference.company_calendar(db)
    if not calendar.is_working_day(run_date):
        raise InvoiceError(_bad_date_words(db, run_date))


# ---- what may be paid -------------------------------------------------------------------------


def _bank_ok(db: Session, supplier: str) -> tuple[bool, str | None]:
    """A supplier is paid only to a verified account, and not while a new account waits for its check (SAP practice,
    11 Dec): verified or rejected, the hold ends by itself."""
    waiting = db.execute(
        text(
            "select 1 from supplier_bank_candidate where supplier_code = :c and status = 'pending' union all "
            "select 1 from proposal where action = 'supplier.set_bank' and status = 'pending' "
            "and payload->>'supplier' = :c limit 1"
        ),
        {"c": supplier},
    ).first()
    if waiting:
        return False, BANK_CHANGE_HELD
    verified = db.execute(
        text("select 1 from supplier_bank_account where supplier_code = :c and verified limit 1"), {"c": supplier}
    ).first()
    if not verified:
        return False, BANK_NOT_VERIFIED
    return True, None


def invoice_problem(
    db: Session,
    invoice_no: str,
    run_date: date,
    window_days: int,
    *,
    ignore_window: bool = False,
    ignore_run: str | None = None,
    allow_unconfirmed_tds: bool = False,
) -> str | None:
    """Why an invoice may not be paid in a run on this date, or None when it may (12.2.2)."""
    inv = db.execute(text("select * from invoice where no = :n"), {"n": invoice_no}).mappings().first()
    if inv is None or inv["type"] != "invoice":
        return "not an invoice"
    if inv["payment_block"] != "none":
        return f"blocked: {inv['block_reason'] or inv['payment_block']}"
    if inv["status"] != "approved":
        return f"invoice {inv['status']}"
    if inv["booked_at"] is None:
        return "not booked"
    if inv["in_run"] is not None and inv["in_run"] != ignore_run:
        return f"in run {inv['in_run']}"
    due = inv["pay_by"] or inv["due_date"]
    if due is None:
        return "no due date"
    if not ignore_window and due > run_date + timedelta(days=window_days):
        return "not due yet"
    if not allow_unconfirmed_tds and pending_tds(db, [invoice_no]):
        return "TDS to confirm"
    ok, why = _bank_ok(db, str(inv["supplier_code"]))
    if not ok:
        return why
    pending_advance = db.execute(
        text(
            "select r.po_no from advance_request r join invoice_line il on il.po_no = r.po_no "
            "where il.invoice_no = :n and r.status in ('approved', 'in_run') limit 1"
        ),
        {"n": invoice_no},
    ).scalar()
    if pending_advance:
        return f"advance on {pending_advance} not settled"
    return None


def pending_tds(db: Session, invoices: list[str]) -> list[str]:
    return list(
        db.execute(
            text(
                "select distinct invoice_no from tds_entry where invoice_no = any(:invoices) "
                "and status = 'proposed' order by invoice_no"
            ),
            {"invoices": invoices},
        ).scalars()
    )


def advance_problem(db: Session, request_id: int, *, allow_in_run: bool = False) -> str | None:
    req = (
        db.execute(
            text(
                "select r.*, po.status as po_status from advance_request r join po on po.no = r.po_no where r.id = :i"
            ),
            {"i": request_id},
        )
        .mappings()
        .first()
    )
    if req is None:
        return "advance request does not exist"
    if req["status"] != "approved" and not (allow_in_run and req["status"] == "in_run"):
        return f"advance {req['status']}"
    if req["po_status"] == "cancelled":
        return "order cancelled"
    ok, why = _bank_ok(
        db, str(db.execute(text("select supplier_code from po where no = :p"), {"p": req["po_no"]}).scalar())
    )
    if not ok:
        return why
    return None


def due_invoices(db: Session, run_date: date, window_days: int | None = None) -> list[dict[str, Any]]:
    """Approved invoices a run on this date would pay: due by the run date plus the window (their pay-by day), or
    whose early-payment discount would be lost by waiting. Small suppliers first."""
    window = window_days if window_days is not None else int(settings.value(db, "payment_run_window_days", "7"))
    take = settings.value(db, "payment_take_discounts", "true") == "true"
    rows = db.execute(
        text(
            "select i.no, i.supplier_code, i.due_date, i.pay_by, i.total, "
            "(s.msme_category in ('micro', 'small')) as msme, coalesce(t.discount_pct, 0) as discount_pct, "
            "(select min(g.accepted_on + make_interval(days => :noag))::date from invoice_line il "
            " join gr_line gl on gl.po_no = il.po_no and gl.po_line_no = il.po_line_no "
            " join goods_receipt g on g.no = gl.gr_no where il.invoice_no = i.no) as msme_deadline "
            "from invoice i join supplier s on s.code = i.supplier_code "
            "left join payment_terms t on t.code = s.payment_terms_code "
            "where i.type = 'invoice' and i.status = 'approved' and i.payment_block = 'none' "
            "and i.booked_at is not null and i.in_run is null "
            "and coalesce(i.pay_by, i.due_date) <= :d + make_interval(days => :w + 120) "
            "order by (s.msme_category in ('micro', 'small')) desc, i.due_date, i.no"
        ),
        {"d": run_date, "w": window, "noag": int(settings.value(db, "msme_no_agreement_days", "15"))},
    ).mappings()
    out: list[dict[str, Any]] = []
    for r in rows:
        row = dict(r)
        due = row["pay_by"] or row["due_date"]
        if due <= run_date + timedelta(days=window):
            if invoice_problem(db, row["no"], run_date, window) is None:
                out.append(row)
            continue
        if take and D(row["discount_pct"]) > 0:
            p = payment.payable(db, row["no"], run_date)
            if p.discount > 0 and p.window_end is not None and p.window_end <= run_date + timedelta(days=window):
                if invoice_problem(db, row["no"], run_date, window, ignore_window=True) is None:
                    out.append(row)
    return out


def _chosen_invoices(db: Session, run_date: date, numbers: list[str]) -> list[dict[str, Any]]:
    """The invoices Finance chose, in the order given; one that may not be paid in a run stops the whole choice."""
    chosen = list(dict.fromkeys(numbers))
    if not chosen:
        raise InvoiceError("choose at least one invoice for the run")
    for no in chosen:
        problem = invoice_problem(db, no, run_date, 0, ignore_window=True)
        if problem:
            raise InvoiceError(f"{no} cannot be paid in a run: {problem}")
    found = {
        str(r["no"]): dict(r)
        for r in db.execute(text("select no, supplier_code from invoice where no = any(:n)"), {"n": chosen}).mappings()
    }
    return [found[no] for no in chosen]


def held_back(db: Session, run_date: date, window_days: int | None = None) -> list[dict[str, Any]]:
    """The invoices that are approved and near their date but held back, with the reason in plain words."""
    window = window_days if window_days is not None else int(settings.value(db, "payment_run_window_days", "7"))
    rows = db.execute(
        text(
            "select i.no, i.supplier_code, i.due_date, i.pay_by, i.total from invoice i "
            "join supplier s on s.code = i.supplier_code where i.type = 'invoice' "
            "and i.status not in ('cancelled', 'paid', 'received') "
            "and coalesce(i.pay_by, i.due_date) <= :d + make_interval(days => :w) "
            "order by i.due_date, i.no"
        ),
        {"d": run_date, "w": window},
    ).mappings()
    out = []
    for r in rows:
        why = invoice_problem(db, r["no"], run_date, window)
        if why and why not in ("not due yet", "not an invoice"):
            out.append({**dict(r), "reason": why})
    return out


def due_advances(db: Session, po_nos: list[str] | None = None) -> list[dict[str, Any]]:
    """Approved advance requests to pay in the next run (12.6.3). An advance is paid only once a person approved it."""
    rows = db.execute(
        text(
            "select r.id, r.po_no, r.pct, r.gross, r.taxable, po.supplier_code, po.total as order_total, "
            "po.taxable as order_taxable from advance_request r join po on po.no = r.po_no "
            "where r.status = 'approved' order by r.id"
        )
    ).mappings()
    out = []
    for r in rows:
        if po_nos and r["po_no"] not in po_nos:
            continue
        if advance_problem(db, int(r["id"])) is None:
            out.append(dict(r))
    return out


# ---- who pays ----------------------------------------------------------------------------------


# The duty each key of an item's people stands for in `sod_rule`, and the words for it.
DUTY_OF = {
    "requester": "requester",
    "request_approver": "request_approver",
    "po_maker": "po_maker",
    "po_approver": "po_approver",
    "receiver": "receiver",
    "service": "service_confirmer",
    "invoice": "invoice_approver",
    "advance": "advance_requester",
    "bank": "bank_changer",
}
DID = {
    "requester": "asked for it",
    "request_approver": "approved the request",
    "po_maker": "made the order",
    "po_approver": "approved the order",
    "receiver": "received the goods",
    "service": "confirmed the service",
    "invoice": "approved the invoice",
    "advance": "asked for the advance",
    "bank": "entered the supplier's bank change",
}
NO_INDEPENDENT = "no other signer of the run is independent of it"


def _person(db: Session, stored: str | None) -> str | None:
    """A duty holder as an organisation code: a login id (with or without 'user:') is mapped, a code stays."""
    if not stored:
        return None
    raw = str(stored).removeprefix("user:")
    return (org_code_of(db, int(raw)) or raw) if raw.isdigit() else raw


def _people_of(db: Session, stored: Any) -> set[str]:
    return {p for s in stored if (p := _person(db, s))}


def _bank_people(db: Session, supplier: str | None) -> set[str]:
    """Who entered the supplier's bank account now in use, or asked for it through a bank-details link (never its
    verifier: verifying is the control)."""
    if not supplier:
        return set()
    stored = db.execute(
        text(
            "select submitted_by from supplier_bank_account where supplier_code = :c and coalesce(verified, false) "
            "union select l.asked_by from bank_details_link l join supplier_bank_candidate c on c.id = l.candidate_id "
            "where c.supplier_code = :c and c.status = 'live'"
        ),
        {"c": supplier},
    ).scalars()
    return _people_of(db, stored)


def _order_people(db: Session, po_nos: set[str]) -> tuple[set[str], set[str]]:
    """The orders' makers (`orders/workflow.makers`: buyer, submitter, reviser, awarder and the rest) and the people who
    approved them."""
    from p2p.orders import workflow as po_workflow  # noqa: PLC0415 - orders build on approvals, not on payments

    if not po_nos:
        return set(), set()
    makers: set[str] = set()
    for po in db.execute(text("select * from po where no = any(:p)"), {"p": list(po_nos)}).mappings():
        makers |= po_workflow.makers(db, dict(po))
    approvers = db.execute(
        text("select acted_by from po_approval_step where po_no = any(:p) and status = 'approved' and acted_by is not null"),
        {"p": list(po_nos)},
    ).scalars()  # fmt: skip
    return makers, _people_of(db, approvers)


# the requests behind an invoice: the line's own request and every request a combined line buys for (0259)
_INVOICE_REQUESTS = """
select pl.request_no as no from invoice_line il join po_line pl on pl.po_no = il.po_no and pl.line_no = il.po_line_no
 where il.invoice_no = :n and pl.request_no is not null
union
select s.request_no from invoice_line il join po_line_source s on s.po_no = il.po_no and s.po_line_no = il.po_line_no
 where il.invoice_no = :n and s.status <> 'cancelled'
"""


def _item_people(db: Session, *, invoice_no: str | None = None, request_id: int | None = None) -> dict[str, set[str]]:
    """Who already has a duty on an item: its requests' requesters, on-behalf people and approvers, the orders' makers
    and approvers, the goods' receivers, the service's confirmer, everyone who approved the invoice or released one of
    its holds, the advance's requester, and who entered or asked for the supplier's bank account."""
    out = _no_people()
    if invoice_no:
        for r in db.execute(
            text(f"select requester, on_behalf_of from request where no in ({_INVOICE_REQUESTS})"),  # noqa: S608 - constant
            {"n": invoice_no},
        ):
            out["requester"].update(str(c) for c in r if c)
        out["request_approver"] = _people_of(
            db,
            db.execute(
                text(
                    f"select distinct acted_by from approval_step where request_no in ({_INVOICE_REQUESTS}) "  # noqa: S608
                    "and status = 'approved' and acted_by is not null"
                ),
                {"n": invoice_no},
            ).scalars(),
        )
        po_nos = {
            str(r[0])
            for r in db.execute(
                text("select distinct po_no from invoice_line where invoice_no = :n and po_no is not null"),
                {"n": invoice_no},
            )
        }
        out["po_maker"], out["po_approver"] = _order_people(db, po_nos)
        out["receiver"].update(
            str(r[0])
            for r in db.execute(
                text(
                    "select distinct g.received_by from invoice_line il join gr_line gl on gl.po_no = il.po_no "
                    "and gl.po_line_no = il.po_line_no join goods_receipt g on g.no = gl.gr_no "
                    "where il.invoice_no = :n and g.status <> 'reversed' and g.received_by is not null"
                ),
                {"n": invoice_no},
            )
        )
        out["service"].update(
            str(r[0])
            for r in db.execute(
                text(
                    "select distinct e.accepted_by from service_entry e join invoice_line il "
                    "on il.po_no = e.po_no and il.po_line_no = e.po_line_no "
                    "where il.invoice_no = :n and e.accepted_by is not null"
                ),
                {"n": invoice_no},
            )
        )
        # who approved the bill or released a hold: the last one is on the invoice, every earlier one on its match rows
        # and approval steps (a later release overwrites invoice.approved_by)
        out["invoice"] = _people_of(
            db,
            db.execute(
                text(
                    "select approved_by from invoice where no = :n and approved_by is not null "
                    "union select resolved_by from match_result where invoice_no = :n and resolved_by is not null "
                    "union select acted_by from invoice_approval_step where invoice_no = :n and status = 'approved' "
                    "and acted_by is not null"
                ),
                {"n": invoice_no},
            ).scalars(),
        )
        supplier = db.execute(text("select supplier_code from invoice where no = :n"), {"n": invoice_no}).scalar()
        out["bank"] = _bank_people(db, supplier)
    if request_id is not None:
        row = db.execute(
            text(
                "select a.requested_by, a.po_no, p.supplier_code from advance_request a "
                "left join po p on p.no = a.po_no where a.id = :i"
            ),
            {"i": request_id},
        ).first()
        if row is not None:
            if row[0]:
                out["advance"].add(str(row[0]))
            makers, approvers = _order_people(db, {str(row[1])} if row[1] else set())
            out["po_maker"] |= makers
            out["po_approver"] |= approvers
            out["bank"] |= _bank_people(db, row[2])
    return out


def single_signer(db: Session) -> bool:
    """A small team's setting: one finance person may review, sign and record a run (its one reader is settlement's)."""
    from p2p.invoices import settlement  # noqa: PLC0415 - settlement builds on this module

    return settlement.single_signer(db)


def _no_people() -> dict[str, set[str]]:
    return {key: set() for key in DUTY_OF}


def _ties(
    people: dict[str, set[str]], payer: str, rules: dict[tuple[str, str], sod_rules.Rule], modes: tuple[str, ...]
) -> list[tuple[str, sod_rules.Rule]]:
    """The payer's duties on the item whose rule has one of these modes, in a fixed order."""
    return [
        (key, rule)
        for key, holders in people.items()
        if payer in holders and (rule := rules[(DUTY_OF[key], sod_rules.PAYER)]).mode in modes
    ]


def _why_left_out(
    db: Session, people: dict[str, set[str]], payer: str, rules: dict[tuple[str, str], sod_rules.Rule] | None = None
) -> str | None:
    """Why this payer is tied to the item (a duty its rule blocks or that needs another signer), or None."""
    rules = rules if rules is not None else sod_rules.rules_on(db, business_today())
    tied = _ties(people, payer, rules, (sod_rules.BLOCK, sod_rules.NEEDS_INDEPENDENT))
    if not tied:
        return None
    return f"{name_of(db, payer)} {DID[tied[0][0]]} and approves this run"


def _verdict(
    db: Session, people: dict[str, set[str]], steps: list[set[str]], rules: dict[tuple[str, str], sod_rules.Rule]
) -> str | None:
    """None when these signers may pay the item: nobody who signs holds a duty its rule blocks, and at least one step is
    signed by someone who holds none of its duties (owner, 12 Dec). A step with a delegate counts only when both are
    independent, since either may sign it. Otherwise the reason, naming each tied signer."""
    everyone = sorted({p for step in steps for p in step})
    for payer in everyone:
        if blocked := _ties(people, payer, rules, (sod_rules.BLOCK,)):
            return f"{name_of(db, payer)} {DID[blocked[0][0]]} and approves this run"
    if any(all(_why_left_out(db, people, p, rules) is None for p in step) for step in steps if step):
        return None
    tied = [w for p in everyone if (w := _why_left_out(db, people, p, rules))]
    return "; ".join(tied) + f"; {NO_INDEPENDENT}"


def _step_people(steps: list[approval_rules.Step]) -> list[set[str]]:
    return [{s.approver} | ({s.delegate} if s.delegate else set()) for s in steps]


def _run_steps(db: Session, run_no: str, *, signed_only: bool = False) -> list[set[str]]:
    """Each step's people: who signed it, else whoever may (the approver and the delegate)."""
    out = []
    for r in db.execute(
        text("select approver, delegate, approved_by from payment_run_approval where run_no = :r order by step"),
        {"r": run_no},
    ).mappings():
        if r["approved_by"]:
            out.append({str(r["approved_by"])})
        elif not signed_only:
            out.append({str(r["approver"])} | ({str(r["delegate"])} if r["delegate"] else set()))
    return out


def _left_out_of(db: Session, run_no: str) -> set[str]:
    """What this run already took out (audit rows `payment_run.item_removed`): a debit note left out stays out when a
    payment is worked out again, though the supplier still has it to pay."""
    return {
        str(r[0])
        for r in db.execute(
            text(
                "select after->>'item' from audit_event where action = 'payment_run.item_removed' "
                "and entity = 'payment_run' and entity_id = :r"
            ),
            {"r": run_no},
        )
    }


def _items(
    db: Session, run_no: str, pay_no: str | None = None
) -> list[tuple[str, str | None, str, dict[str, set[str]]]]:
    """What the duty test judges, one by one: each invoice a payment covers, each debit note of the supplier's it pays,
    and each advance (payment, invoice or None, the item's name, its people). The same unit everywhere: planning, each
    approval step, the file and the recorder."""
    out: list[tuple[str, str | None, str, dict[str, set[str]]]] = []
    for p in db.execute(
        text(
            "select no, type, po_no from payment where run_no = :r and (cast(:p as text) is null or no = :p) order by no"
        ),
        {"r": run_no, "p": pay_no},
    ).mappings():
        if p["type"] == "advance":
            request_id = db.execute(
                text("select request_id from advance where payment_no = :p"), {"p": p["no"]}
            ).scalar()
            people = _item_people(db, request_id=int(request_id)) if request_id is not None else _no_people()
            out.append((str(p["no"]), None, str(p["po_no"] or p["no"]), people))
            continue
        for invoice_no in db.execute(
            text(
                "select a.invoice_no from payment_allocation a join invoice i on i.no = a.invoice_no "
                "where a.payment_no = :p and (i.type = 'invoice' or (i.type = 'debit_note' and a.amount > 0 "
                "and i.issuer is distinct from 'company')) order by a.invoice_no"
            ),
            {"p": p["no"]},
        ).scalars():
            out.append((str(p["no"]), str(invoice_no), str(invoice_no), _item_people(db, invoice_no=str(invoice_no))))
    return out


def _drop_unpaid(
    db: Session, run_no: str, steps: list[set[str]], actor: Actor, *, preview_tds: bool = False
) -> list[dict[str, str]]:
    """Take out each item these signers may not pay (an invoice leaves its payment, which is worked out again; an
    advance leaves with its payment), with the reason. The run may shrink, never grow."""
    run_date = db.execute(text("select run_date from payment_run where no = :r"), {"r": run_no}).scalar_one()
    rules = sod_rules.rules_on(db, run_date)
    out: list[dict[str, str]] = []
    changed: set[str] = set()
    for pay_no, invoice_no, item, people in _items(db, run_no):
        why = _verdict(db, people, steps, rules)
        if not why:
            continue
        if invoice_no is None:
            _remove_payment(db, run_no, pay_no, why, actor)
        else:
            _remove_invoice(db, run_no, pay_no, invoice_no, why, actor)
            changed.add(pay_no)
        out.append({"item": item, "reason": why})
    for pay_no in sorted(changed):
        _rebuild_payment(db, run_no, pay_no, actor, preview_tds=preview_tds)
    if out:
        _after_shrink(db, run_no, actor)
    return out


def independent_signed(db: Session, payment_no: str) -> bool:
    """True when every item of the payment has someone who signed its run and holds none of its duties (the test the
    bank file and the recorder follow: whoever approved an invoice may file and record it when an independent person
    signed the run)."""
    run = db.execute(
        text("select p.run_no, r.run_date from payment p join payment_run r on r.no = p.run_no where p.no = :p"),
        {"p": payment_no},
    ).first()
    if run is None:
        return False
    steps = _run_steps(db, str(run[0]), signed_only=True)
    rules = sod_rules.rules_on(db, run[1])
    items = _items(db, str(run[0]), payment_no)
    return bool(steps) and all(_verdict(db, people, steps, rules) is None for *_, people in items)


def _log_shared(db: Session, run_no: str, run_date: date, actor: Actor) -> None:
    """When the run is approved: each signer who holds an allowed duty on an item it pays (paid because another signer
    is independent, or a pair the company allows) is one `sod.exception` row, for the Manager's monthly review."""
    rules = sod_rules.rules_on(db, run_date)
    signers = sorted({p for step in _run_steps(db, run_no, signed_only=True) for p in step})
    uses: dict[tuple[str, str], list[str]] = {}
    for _, _, item, people in _items(db, run_no):
        for payer in signers:
            for key, _rule in _ties(people, payer, rules, (sod_rules.NEEDS_INDEPENDENT, sod_rules.ALLOWED_LOGGED)):
                uses.setdefault((payer, key), []).append(item)
    for (payer, key), items in sorted(uses.items()):
        rule = rules[(DUTY_OF[key], sod_rules.PAYER)]
        why = (
            "another signer of the run holds no duty on it"
            if rule.mode == sod_rules.NEEDS_INDEPENDENT
            else "the company allows it"
        )
        sod_rules.record_exception(
            db, actor, "payment_run", run_no, rule, f"{name_of(db, payer)} {DID[key]} and signed the run: {why}",
            who=payer, duty=DUTY_OF[key], items=sorted(set(items)),
        )  # fmt: skip


# ---- planning a run ---------------------------------------------------------------------------


def _closed_words(total: Decimal) -> str:
    return f"no approval rule names who approves a payment run of {format_inr(total)}"


def _take(
    db: Session, run_no: str, due: list[dict[str, Any]], advances: list[dict[str, Any]]
) -> tuple[list[str], list[int]]:
    """Take what no other live run holds. A row that does not update is not taken (12.2.1)."""
    invoices: list[str] = []
    for row in due:
        taken = db.execute(
            text("update invoice set in_run = :r where no = :n and in_run is null returning no"),
            {"r": run_no, "n": row["no"]},
        ).first()
        if taken:
            invoices.append(str(row["no"]))
    taken_advances: list[int] = []
    for row in advances:
        got = db.execute(
            text("update advance_request set status = 'in_run' where id = :i and status = 'approved' returning id"),
            {"i": row["id"]},
        ).first()
        if got:
            taken_advances.append(int(row["id"]))
    return invoices, taken_advances


def _bank_account(db: Session, supplier: str) -> int | None:
    return db.execute(
        text(
            "select id from supplier_bank_account where supplier_code = :c and verified "
            "order by verified_on desc nulls last, id desc limit 1"
        ),
        {"c": supplier},
    ).scalar()


def _mode(net: Decimal, rtgs_from: Decimal) -> str:
    return "rtgs" if net > rtgs_from else "neft"


def _advance_preview(db: Session, request: dict[str, Any], run_date: date) -> Decimal:
    """The tax that will be held back from the advance when it is paid (no row is written yet, DF-17)."""
    from p2p.invoices import tds  # noqa: PLC0415 - tds builds on this module

    rows = tds.preview_advance(db, str(request["po_no"]), D(request["taxable"]), run_date)
    return sum((r.amount for r in rows), D(0))


def _insert_advance_payment(
    db: Session, request: dict[str, Any], run_no: str, run_date: date, rtgs_from: Decimal
) -> tuple[str, Decimal]:
    gross, taxable = D(request["gross"]), D(request["taxable"])
    hold = _advance_preview(db, request, run_date)
    net = gross - hold
    pay_no = numbering.next_number(db, "payment", run_date)
    db.execute(
        text(
            "insert into payment (no, run_no, type, supplier_code, po_no, amount, tds_amount, msme_interest, mode, "
            "reference, status, bank_account_id) values (:n, :r, 'advance', :s, :p, :a, :t, 0, :m, :p, 'planned', :b)"
        ),
        {
            "n": pay_no, "r": run_no, "s": request["supplier_code"], "p": request["po_no"], "a": net,
            "t": hold, "m": _mode(net, rtgs_from), "b": _bank_account(db, str(request["supplier_code"])),
        },
    )  # fmt: skip
    db.execute(
        text("insert into advance (payment_no, po_no, gross, taxable, request_id) values (:n, :p, :g, :t, :r)"),
        {"n": pay_no, "p": request["po_no"], "g": gross, "t": taxable, "r": request["id"]},
    )
    db.execute(
        text("update advance_request set payment_no = :p, status = 'in_run' where id = :i"),
        {"p": pay_no, "i": request["id"]},
    )
    return pay_no, net


def _insert_supplier_payment(
    db: Session,
    supplier: str,
    invoices: list[str],
    run_no: str,
    run_date: date,
    rtgs_from: Decimal,
    *,
    preview_tds: bool = False,
) -> tuple[str, Decimal] | None:
    """One payment for a supplier: its invoices, the notes against them (oldest first, never more than is due)."""
    cash = D(0)
    tds_total = D(0)
    interest = D(0)
    parts: list[dict[str, Any]] = []
    for no in invoices:
        p = payment.payable(db, no, run_date, preview_tds=preview_tds)
        line = {
            "no": no, "total": p.total, "tds": p.tds, "advance": p.advance, "discount": p.discount,
            "interest": p.interest, "cash": max(p.total - p.tds - p.advance - p.discount, D(0)),
        }  # fmt: skip
        parts.append(line)
        cash += max(p.total - p.tds - p.advance - p.discount, D(0))
        tds_total += p.tds
        interest += p.interest
    if not parts:
        return None
    notes = payment._approved_notes(db, supplier, set(invoices))  # noqa: SLF001 - one company, one rule for notes
    used, left = rules.offset(cash, notes)
    debits = payment.supplier_debits(db, supplier, set(invoices))
    amount = left + interest + sum((left_ for _, left_ in debits), D(0))
    pay_no = numbering.next_number(db, "payment", run_date)
    db.execute(
        text(
            "insert into payment (no, run_no, type, supplier_code, amount, tds_amount, msme_interest, mode, reference, "
            "status, bank_account_id) values (:n, :r, 'invoice', :s, :a, :t, :i, :m, :ref, 'planned', :b)"
        ),
        {
            "n": pay_no, "r": run_no, "s": supplier, "a": amount, "t": tds_total, "i": interest,
            "m": _mode(amount, rtgs_from), "ref": ", ".join(invoices)[:200], "b": _bank_account(db, supplier),
        },
    )  # fmt: skip
    for part in parts:
        db.execute(
            text("insert into payment_allocation (payment_no, invoice_no, amount, discount) values (:p, :i, :a, :d)"),
            {"p": pay_no, "i": part["no"], "a": part["total"] - part["tds"] - part["advance"], "d": part["discount"]},
        )
    for note_no, used_amount in used:
        db.execute(
            text("insert into payment_allocation (payment_no, invoice_no, amount) values (:p, :i, :a)"),
            {"p": pay_no, "i": note_no, "a": -used_amount},
        )
    _allocate_debits(db, pay_no, debits)
    return pay_no, amount


def _allocate_debits(db: Session, pay_no: str, debits: list[tuple[str, Decimal]]) -> None:
    """The supplier's own debit notes are paid with its invoices: each a positive part of the payment."""
    for note_no, left in debits:
        db.execute(
            text("insert into payment_allocation (payment_no, invoice_no, amount) values (:p, :i, :a)"),
            {"p": pay_no, "i": note_no, "a": left},
        )


def propose_run(
    db: Session,
    run_date: date,
    user_id: int | None,
    *,
    window_days: int | None = None,
    include_advances: bool = True,
    advances_only: bool = False,
    po_nos: list[str] | None = None,
    invoice_nos: list[str] | None = None,
    tenant: str | None = None,
    automatic_on: date | None = None,
) -> dict[str, Any]:
    """Prepare a run for Finance review when made by the system, or for sign-off when made by Finance. Finance may name
    the invoices to pay (each must be payable now, whatever its due date); otherwise the run takes what is due."""
    automatic = user_id is None
    if automatic != (automatic_on is not None):
        raise ValueError("an automatic payment run needs its payment day and the service actor")
    actor = AUTOMATIC if user_id is None else user(user_id)
    check_run_date(db, run_date)
    window = window_days if window_days is not None else int(settings.value(db, "payment_run_window_days", "7"))
    if not 0 <= window <= input_policy.PAYMENT_WINDOW_MAX:
        raise InvoiceError(f"Payment window days must be between 0 and {input_policy.PAYMENT_WINDOW_MAX}.")
    db.execute(text("select pg_advisory_xact_lock(hashtext('payment_run'))"))
    left_out: list[dict[str, str]] = []
    if automatic_on is not None:
        if db.execute(
            text(
                "select 1 from audit_event where action = 'payment_run.propose' and entity = 'payment_run' "
                "and after->>'automatic_on' = :d limit 1"
            ),
            {"d": automatic_on.isoformat()},
        ).first():
            return {}
        due, left_out = _automatic_selection(db, automatic_on, window)
        advances: list[dict[str, Any]] = []
    else:
        due = (
            []
            if advances_only
            else (
                _chosen_invoices(db, run_date, invoice_nos)
                if invoice_nos is not None
                else due_invoices(db, run_date, window)
            )
        )
        advances = due_advances(db, po_nos) if (include_advances or advances_only) else []
        if invoice_nos is None and not advances_only:
            left_out.extend(
                {"item": str(r["no"]), "reason": BANK_CHANGE_HELD}
                for r in held_back(db, run_date, window)
                if r["reason"] == BANK_CHANGE_HELD
            )
    if not due and not advances:
        raise NothingDue("nothing is due: no approved invoice or advance falls in this window")
    run_no = numbering.next_number(db, "payment_run", run_date)
    account = db.execute(
        text(
            "select code from company_bank_account where purpose is null or purpose = 'payments' order by code limit 1"
        )
    ).scalar()
    db.execute(
        text("insert into payment_run (no, run_date, company_bank_account, proposed_by, status) values (:n, :d, :a, :u, 'proposed')"),
        {"n": run_no, "d": run_date, "a": account, "u": actor.id},
    )  # fmt: skip
    invoices, request_ids = _take(db, run_no, due, advances)
    by_id = {int(a["id"]): a for a in advances}
    rtgs_from = settings.number(db, "rtgs_from", "200000.00")
    total = D(0)
    for request_id in request_ids:
        _, amount = _insert_advance_payment(db, by_id[request_id], run_no, run_date, rtgs_from)
        total += amount
    by_supplier: dict[str, list[str]] = {}
    for row in due:
        if row["no"] in invoices:
            by_supplier.setdefault(str(row["supplier_code"]), []).append(str(row["no"]))
    for supplier, numbers in by_supplier.items():
        made = _insert_supplier_payment(db, supplier, numbers, run_no, run_date, rtgs_from, preview_tds=automatic)
        if made:
            total += made[1]
    maker = org_code_of(db, user_id) if user_id is not None else None
    proposer = maker if not single_signer(db) else None
    if automatic_on is not None:
        rule, steps, total, conflicts = _automatic_chain(db, run_no, run_date, total, actor, preview_tds=True)
    else:
        rule, steps = _resolve_run_chain(db, run_date, total, proposer, maker=maker)
        steps = _with_cosigner(db, run_date, total, steps, [people for *_, people in _items(db, run_no)], maker)
        conflicts = _leave_out_conflicts(db, run_no, steps, actor)
        total = _run_total(db, run_no)
    left_out.extend(conflicts)
    _require_items(db, run_no)
    evidence: dict[str, Any] = {}
    if automatic_on is not None:
        kept = set(run_invoices(db, run_no))
        included = [row for row in due if row["no"] in kept]
        evidence = _automatic_evidence(db, automatic_on, window, total, included, left_out)
        db.execute(text("update payment_run set total = :t where no = :n"), {"t": total, "n": run_no})
        if tenant:
            _notify_finance(db, tenant, run_no, evidence["decisions"][0])
    else:
        _send_for_approval(db, run_no, run_date, total, actor, rule, steps, left_out)
    from p2p.invoices import bank_cooling  # noqa: PLC0415 - it reads the supplier records, which import this module

    cooling = [
        {k: str(v) for k, v in f.items() if k in ("payment", "supplier", "changed_on", "paid_from")}
        for f in bank_cooling.flags(db, run_no)
    ]
    audit.record(
        db, actor, "payment_run.propose", "payment_run", run_no,
        after={
            "bank_changed_recently": cooling,
            "total": total, "rule": f"{rule.code} v{rule.version}", "cosign": _cosign_label(rule, steps),
            "sod_rules": _rule_labels(db, run_date), "approvers": [s.approver for s in steps], "left_out": left_out,
            "invoices": len(run_invoices(db, run_no)), "advances": len(request_ids), **evidence,
        },
    )  # fmt: skip
    if left_out and user_id is not None:
        _left_out_task(db, tenant, run_no, user_id, left_out)
    db.commit()
    return {
        "run": run_no,
        "status": "proposed",
        "total": total,
        "left_out": left_out,
        "bank_changed_recently": cooling,
        **evidence,
    }


def _resolve_run_chain(
    db: Session, run_date: date, total: Decimal, requester: str | None, *, maker: str | None = None
) -> tuple[approval_rules.ApprovalRule, list[approval_rules.Step]]:
    try:
        rule = approval_rules.find_rule(db, "payment_run", total, run_date)
        steps = approval_rules.resolve_chain(
            db, rule.roles, requester=requester, department=None, on_date=run_date, sources=rule.sources
        )
    except approval_rules.ApprovalRuleError as exc:
        raise InvoiceError(_closed_words(total) if "no approval rule" in str(exc) else str(exc)) from None
    if not steps:
        raise InvoiceError(_closed_words(total))
    _own_people(db, rule, steps, maker)
    return rule, steps


def _own_people(
    db: Session, rule: approval_rules.ApprovalRule, steps: list[approval_rules.Step], maker: str | None
) -> None:
    """Each role of a run's rule is a person of its own, in order (owner, 11 Dec: above the limit the Manager approves
    after Finance, never the same person), and only the first step may be the person who made the run."""
    if len(steps) < len(rule.roles):
        raise InvoiceError(
            f"segregation of duties: {rule.code} needs {len(rule.roles)} different people "
            f"({' then '.join(rule.roles)}) to approve this run; one person holds two of these steps or made the run"
        )
    late = next((s for s in steps[1:] if maker and s.approver == maker), None)
    if late is not None:
        raise InvoiceError(
            f"segregation of duties: {name_of(db, maker or '')} made this run and cannot also approve it as {late.role}"
        )


def _with_cosigner(
    db: Session,
    run_date: date,
    total: Decimal,
    steps: list[approval_rules.Step],
    items: list[dict[str, set[str]]],
    maker: str | None,
) -> list[approval_rules.Step]:
    """Where an item has no signer free of its duties, the co-signer of the rule `payment_run_cosign` joins the run
    instead of the item being left out (owner, 12 Dec: up to Rs 5 L Finance signs alone; when Finance holds a duty on an
    item, e.g. it released a hold by hand, the Manager signs too). No row, or a co-signer who is tied too: no change."""
    rules = sod_rules.rules_on(db, run_date)
    stuck = [people for people in items if _verdict(db, people, _step_people(steps), rules) is not None]
    if not stuck:
        return steps
    taken = {s.approver for s in steps} | {s.delegate for s in steps if s.delegate} | ({maker} if maker else set())
    try:
        rule = approval_rules.find_rule(db, COSIGN, total, run_date)
        extra = approval_rules.resolve_chain(
            db, rule.roles, requester=None, department=None, on_date=run_date, sources=rule.sources,
            exclude=frozenset(taken),
        )  # fmt: skip
    except approval_rules.ApprovalRuleError:
        return steps
    joined = steps + extra
    rescues = any(_verdict(db, people, _step_people(joined), rules) is None for people in stuck)
    # never at the cost of an item the run could pay without the co-signer (one that blocks the co-signer)
    harms = any(
        _verdict(db, people, _step_people(joined), rules) is not None for people in items if people not in stuck
    )
    return joined if rescues and not harms else steps


def _cosign_label(rule: approval_rules.ApprovalRule, steps: list[approval_rules.Step]) -> str | None:
    return next(
        (f"{s.source.code} v{s.source.version}" for s in steps if s.source and s.source.code != rule.code), None
    )


def _rule_labels(db: Session, on: date) -> list[str]:
    return sorted({r.label for r in sod_rules.rules_on(db, on).values()})


def _run_total(db: Session, run_no: str) -> Decimal:
    return D(
        db.execute(text("select coalesce(sum(amount), 0) from payment where run_no = :r"), {"r": run_no}).scalar_one()
    )


def _require_items(db: Session, run_no: str) -> None:
    if not db.execute(text("select 1 from payment where run_no = :r limit 1"), {"r": run_no}).first():
        raise NothingDue("nothing is due: every item waits for someone else to approve it")


def _automatic_selection(db: Session, on: date, window: int) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    due = []
    left_out = []
    for row in payment.automatic_candidates(db, on, on + timedelta(days=window)):
        no = str(row["no"])
        why = invoice_problem(db, no, on, window, ignore_window=True, allow_unconfirmed_tds=True)
        if why:
            if row["price_block"] and row["status"] == "blocked":
                why = "blocked (price difference with the Buyer)"
            elif row["status"] in ("received", "matched", "awaiting_authorisation", "awaiting_approval"):
                why = "not yet approved (" + str(row["status"]).replace("_", " ") + ")"
            left_out.append({"item": no, "reason": why})
        else:
            due.append(row)
    return due, left_out


def _invoice_allocations(db: Session, run_no: str) -> list[tuple[str, str]]:
    return [
        (str(row[0]), str(row[1]))
        for row in db.execute(
            text(
                "select p.no, a.invoice_no from payment p join payment_allocation a on a.payment_no = p.no "
                "join invoice i on i.no = a.invoice_no where p.run_no = :r and i.type = 'invoice' "
                "order by p.no, a.invoice_no"
            ),
            {"r": run_no},
        )
    ]


def run_invoices(db: Session, run_no: str) -> list[str]:
    return [no for _, no in _invoice_allocations(db, run_no)]


def _automatic_chain(
    db: Session, run_no: str, run_date: date, total: Decimal, actor: Actor, *, preview_tds: bool = False
) -> tuple[approval_rules.ApprovalRule, list[approval_rules.Step], Decimal, list[dict[str, str]]]:
    """A changed total can move a run to a different approval band. Recheck until the chain can pay every item."""
    left_out: list[dict[str, str]] = []
    while True:
        rule, steps = _resolve_run_chain(db, run_date, total, None)
        steps = _with_cosigner(db, run_date, total, steps, [people for *_, people in _items(db, run_no)], None)
        dropped = _drop_unpaid(db, run_no, _step_people(steps), actor, preview_tds=preview_tds)
        if not dropped:
            return rule, steps, total, left_out
        left_out.extend(dropped)
        _require_items(db, run_no)
        total = _run_total(db, run_no)


def _automatic_evidence(
    db: Session, on: date, window: int, total: Decimal, due: list[dict[str, Any]], left_out: list[dict[str, str]]
) -> dict[str, Any]:
    through = on + timedelta(days=window)
    words = [
        f"Proposed automatically on {on:%a} {on.day} {on:%b}: {count(len(due), 'invoice')} "
        f"due by {through.day} {through:%b}, Rs {format_inr(total, symbol=False)}"
    ]
    small = [row for row in due if row["msme_deadline"] is not None]
    if small:
        first = small[0]["msme_deadline"]
        suppliers = {row["supplier_code"] for row in small}
        words.append(f"MSME first ({count(len(suppliers), 'supplier')}, earliest deadline {first.day} {first:%b})")
    pending = pending_tds(db, [str(row["no"]) for row in due])
    if pending:
        words.append(
            f"Tax at source worked out for {count(len(pending), 'invoice')}. Finance must confirm it before approval"
        )
    for item in left_out:
        words.append(f"Left out {item['item']}: {item['reason']}")
    return {
        "automatic_on": on, "due_through": through, "window_days": window, "decisions": words,
        "selection": [{"invoice": row["no"], "msme_deadline": row["msme_deadline"]} for row in due],
    }  # fmt: skip


def _notify_finance(db: Session, tenant: str, run_no: str, summary: str) -> None:
    from p2p.agents.capabilities import active_people  # noqa: PLC0415 - active logins in the control database

    for uid in active_people(tenant):
        if permissions.can_anywhere(db, uid, "payment.propose"):
            notifications.notify(
                db, tenant, uid, "payment_run_review", REVIEW_TITLE, summary,
                link=f"#/payments/{run_no}", email=False, commit=False,
            )  # fmt: skip


def shown_status(db: Session, statuses: dict[str, str]) -> dict[str, dict[str, str]]:
    """How each run reads from its payments (run number: status word and counts), for the runs where it differs from
    the stored status: a paid run whose payments were reversed, a run with a payment the bank sent back. One place for
    the list, the page and the trace."""
    if not statuses:
        return {}
    tally: dict[str, dict[str, int]] = {}
    for run_no, status, n in db.execute(
        text("select run_no, status, count(*) from payment where run_no = any(:r) group by run_no, status"),
        {"r": list(statuses)},
    ):
        tally.setdefault(run_no, {})[status] = int(n)
    out = {}
    for run_no, stored in statuses.items():
        shown = rules.run_shown(stored, tally.get(run_no, {}))
        if shown:
            out[run_no] = {"status": shown[0], "note": shown[1]}
    return out


def awaiting_review(run: dict[str, Any]) -> bool:
    return run["proposed_by"] == AUTOMATIC.id and run["status"] == "proposed" and run["proposal_id"] is None


def submit_review(db: Session, run_no: str, user_id: int, tenant: str) -> dict[str, Any]:
    """Finance submits the reviewed run. The Manager can request a code only after this step."""
    row = db.execute(text("select * from payment_run where no = :n for update"), {"n": run_no}).mappings().first()
    if row is None:
        raise InvoiceError(f"{run_no} does not exist")
    if not awaiting_review(dict(row)):
        raise InvoiceError("only an automatic run waiting for Finance review can be submitted")
    check_run_date(db, row["run_date"])
    if not permissions.can_anywhere(db, user_id, "payment.propose"):
        raise InvoiceError("only a person who prepares runs can submit this review")
    pending = pending_tds(db, run_invoices(db, run_no))
    if pending:
        raise InvoiceError(f"Confirm tax at source for {', '.join(pending)} before sending the run for approval.")
    actor = user(user_id)
    left_out = recheck(db, run_no, actor)
    _require_items(db, run_no)
    for pay_no in dict.fromkeys(pay_no for pay_no, _ in _invoice_allocations(db, run_no)):
        _rebuild_payment(db, run_no, pay_no, actor)
    rule, steps, total, conflicts = _automatic_chain(db, run_no, row["run_date"], _run_total(db, run_no), actor)
    signers = {code for step in steps for code in (step.approver, step.delegate) if code}
    if not single_signer(db) and org_code_of(db, user_id) in signers:
        raise InvoiceError("segregation of duties: someone other than the signer must review and submit this run")
    left_out.extend(conflicts)
    _send_for_approval(db, run_no, row["run_date"], total, AUTOMATIC, rule, steps, left_out)
    audit.record(
        db, actor, "payment_run.submit_review", "payment_run", run_no, after={"total": total, "left_out": left_out}
    )
    first = steps[0]
    for person in {first.approver, first.delegate}:
        if (uid := notifications.login_of(db, tenant, person)) is not None:
            notifications.notify(
                db, tenant, uid, "payment_run_signoff", f"Sign off payment run {run_no}", format_inr(total),
                link=f"#/payments/{run_no}", email=False, commit=False,
            )  # fmt: skip
    db.commit()
    return {"run": run_no, "status": "proposed", "total": total, "left_out": left_out}


def _send_for_approval(
    db: Session,
    run_no: str,
    run_date: date,
    total: Decimal,
    maker: Actor,
    rule: approval_rules.ApprovalRule,
    steps: list[approval_rules.Step],
    left_out: list[dict[str, str]],
) -> None:
    for n, step in enumerate(steps, start=1):
        db.execute(
            text(
                "insert into payment_run_approval (run_no, step, role, approver, delegate) "
                "values (:r, :s, :role, :a, :d)"
            ),
            {"r": run_no, "s": n, "role": step.role, "a": step.approver, "d": step.delegate},
        )
    expires = datetime.combine(run_date + timedelta(days=1), time(0, 0), tzinfo=IST).astimezone(UTC)
    what = payment_what(db, run_no)
    saving = D(
        db.execute(
            text(
                "select coalesce(sum(a.discount), 0) from payment_allocation a join payment p on p.no = a.payment_no "
                "where p.run_no = :r"
            ),
            {"r": run_no},
        ).scalar_one()
    )
    pid = proposals.propose(
        db,
        maker,
        action="payment_run.approve",
        summary=f"Pay {what}, {format_inr(total)} in all, on {run_date:%d %b %Y}"
        + (f", saving {format_inr(saving)} in early-payment discount" if saving else "")
        + (f". Left out: {len(left_out)}" if left_out else ""),
        payload={"run_no": run_no},
        required_permission="payment.approve",
        risk="high",
        document="payment_run",
        value=total,
        expires_at=expires,
        commit=False,
    )
    db.execute(
        text("update payment_run set total = :t, proposal_id = :p, rule_code = :rc, rule_version = :rv where no = :n"),
        {"t": total, "p": pid, "rc": rule.code, "rv": rule.version, "n": run_no},
    )


def payment_what(db: Session, run_no: str) -> str:
    invoices = db.execute(
        text(
            "select count(distinct a.invoice_no) from payment_allocation a join payment p on p.no = a.payment_no "
            "join invoice i on i.no = a.invoice_no where p.run_no = :r and i.type = 'invoice' and a.amount > 0"
        ),
        {"r": run_no},
    ).scalar_one()
    suppliers = db.execute(
        text("select count(distinct supplier_code) from payment where run_no = :r"), {"r": run_no}
    ).scalar_one()
    advances = db.execute(
        text("select count(*) from payment where run_no = :r and type = 'advance'"), {"r": run_no}
    ).scalar_one()
    what = f"{count(int(invoices), 'invoice')} to {count(int(suppliers), 'supplier')}" if invoices else ""
    if advances:
        what = (what + " and " if what else "") + count(int(advances), "advance")
    return what or "nothing"


def _leave_out_conflicts(
    db: Session, run_no: str, steps: list[approval_rules.Step], actor: Actor
) -> list[dict[str, str]]:
    """Items no signer of this run may pay: one holds a blocked duty on it, or none holds no duty on it (12.1.4)."""
    return _drop_unpaid(db, run_no, _step_people(steps), actor)


def _left_out_task(db: Session, tenant: str | None, run_no: str, user_id: int, rows: list[dict[str, str]]) -> None:
    if not tenant:
        return
    tasks.create_task(
        db,
        tenant,
        kind="payment_left_out",
        title=f"{run_no}: {count(len(rows), 'item')} left out of the run",
        assignee=user_id,
        sla_hours=24,
        payload={"run": run_no, "items": rows},
        actor=user(user_id),
    )


# ---- ending a run -----------------------------------------------------------------------------


def _release_item(db: Session, run_no: str, pay_no: str) -> None:
    for invoice_no in db.execute(
        text("select invoice_no from payment_allocation where payment_no = :p"), {"p": pay_no}
    ).scalars():
        db.execute(
            text("update invoice set in_run = null where no = :n and in_run = :r"), {"n": invoice_no, "r": run_no}
        )


def _remove_payment(db: Session, run_no: str, pay_no: str, why: str, actor: Actor) -> list[str]:
    """Take one payment out of a run: its items are due again and the run keeps only what is left (12.2.4)."""
    pay = (
        db.execute(text("select type, po_no from payment where no = :p and run_no = :r"), {"p": pay_no, "r": run_no})
        .mappings()
        .first()
    )
    if pay is None:
        return []
    removed: list[str] = []
    for invoice_no in db.execute(
        text("select invoice_no from payment_allocation where payment_no = :p"), {"p": pay_no}
    ).scalars():
        removed.append(str(invoice_no))
    if pay["type"] == "advance":
        request_id = db.execute(text("select request_id from advance where payment_no = :p"), {"p": pay_no}).scalar()
        db.execute(text("delete from advance where payment_no = :p"), {"p": pay_no})
        db.execute(text("delete from tds_entry where payment_no = :p"), {"p": pay_no})
        db.execute(
            text("update advance_request set status = 'approved', payment_no = null where id = :i"), {"i": request_id}
        )
        removed = [str(pay["po_no"] or pay_no)]
    _release_item(db, run_no, pay_no)  # before the allocations go: they are what names the invoice to free
    db.execute(text("delete from payment_allocation where payment_no = :p"), {"p": pay_no})
    db.execute(text("delete from payment where no = :p"), {"p": pay_no})
    for item in removed:
        audit.record(db, actor, "payment_run.item_removed", "payment_run", run_no, after={"item": item, "reason": why})
    _after_shrink(db, run_no, actor)
    return removed


def _after_shrink(db: Session, run_no: str, actor: Actor) -> None:
    left = D(
        db.execute(text("select coalesce(sum(amount), 0) from payment where run_no = :r"), {"r": run_no}).scalar_one()
    )
    run = (
        db.execute(text("select status, proposal_id, file_text from payment_run where no = :r"), {"r": run_no})
        .mappings()
        .one()
    )
    if run["status"] == "cancelled":  # an earlier removal in the same check already ended the run
        return
    if not db.execute(text("select 1 from payment where run_no = :r limit 1"), {"r": run_no}).first():
        who = int(actor.id) if actor.kind == "user" and str(actor.id).isdigit() else None
        cancel(db, run_no, who, "nothing is left to pay", _system=True)
        return
    db.execute(
        text(
            "update payment_run set total = :t, status = case when status = 'file_generated' then 'approved' else status end, "
            "file_text = case when status = 'file_generated' then null else file_text end, "
            "file_hash = case when status = 'file_generated' then null else file_hash end where no = :r"
        ),
        {"t": left, "r": run_no},
    )
    if run["status"] == "proposed" and run["proposal_id"] is not None:
        db.execute(
            text("update proposal set summary = summary || :x where id = :p and status = 'pending'"),
            {"x": f". Changed: now {format_inr(left)}", "p": run["proposal_id"]},
        )


def cancel(db: Session, run_no: str, user_id: int | None, reason: str, *, _system: bool = False) -> None:
    """End a run before its file: its payments are cancelled, its invoices and advances are due again (12.2.3)."""
    run = db.execute(text("select * from payment_run where no = :r for update"), {"r": run_no}).mappings().first()
    if run is None:
        raise InvoiceError(f"{run_no} does not exist")
    # a person cancels a run before its file; the system also ends one whose last payment left after the file (void)
    if run["status"] not in ("proposed", "approved", *(("file_generated",) if _system else ())):
        raise InvoiceError(f"{run_no} is {run['status']}; only a run before its file can be cancelled")
    pays = [str(r[0]) for r in db.execute(text("select no from payment where run_no = :r"), {"r": run_no})]
    for pay_no in pays:
        pay = db.execute(text("select type, po_no from payment where no = :p"), {"p": pay_no}).mappings().first()
        if pay is not None and pay["type"] == "advance":
            request_id = db.execute(
                text("select request_id from advance where payment_no = :p"), {"p": pay_no}
            ).scalar()
            db.execute(text("delete from advance where payment_no = :p"), {"p": pay_no})
            db.execute(text("delete from tds_entry where payment_no = :p"), {"p": pay_no})
            db.execute(
                text("update advance_request set status = 'approved', payment_no = null where id = :i"),
                {"i": request_id},
            )
        _release_item(db, run_no, pay_no)
        db.execute(text("delete from payment_allocation where payment_no = :p"), {"p": pay_no})
    db.execute(
        text("update payment set status = 'cancelled', cancel_reason = :w where run_no = :r"),
        {"w": reason, "r": run_no},
    )
    db.execute(
        text(
            "update payment_run set status = 'cancelled', cancelled_at = now(), cancel_reason = :w, total = 0, "
            "file_text = null, file_hash = null where no = :r"
        ),
        {"w": reason, "r": run_no},
    )
    if run["proposal_id"] is not None:
        db.execute(
            text(
                "update proposal set status = 'expired', decided_at = now(), decision_note = :w "
                "where id = :p and status = 'pending'"
            ),
            {"w": reason, "p": run["proposal_id"]},
        )
        audit.record(
            db,
            user(user_id) if user_id else audit.SYSTEM,
            "proposal.expired",
            "proposal",
            run["proposal_id"],
            reason=reason,
        )
    audit.record(
        db, user(user_id) if user_id else audit.SYSTEM, "payment_run.cancel", "payment_run", run_no,
        before={"status": run["status"]}, after={"status": "cancelled", "cancel_reason": reason}, reason=reason,
    )  # fmt: skip


def recheck(db: Session, run_no: str, actor: Actor) -> list[dict[str, str]]:
    """At every approval step and at the file: take out every item that is no longer payable (12.2.4)."""
    removed: list[dict[str, str]] = []
    run = db.execute(text("select run_date from payment_run where no = :r"), {"r": run_no}).mappings().first()
    if run is None:
        raise InvoiceError(f"{run_no} does not exist")
    window = int(settings.value(db, "payment_run_window_days", "7"))
    for p in list(
        db.execute(text("select no, type from payment where run_no = :r order by no"), {"r": run_no}).mappings()
    ):
        if p["type"] == "advance":
            request_id = db.execute(
                text("select request_id from advance where payment_no = :p"), {"p": p["no"]}
            ).scalar()
            why = (
                advance_problem(db, int(request_id), allow_in_run=True)
                if request_id is not None
                else "advance request gone"
            )
            if why:
                _remove_payment(db, run_no, str(p["no"]), why, actor)
                removed.append({"item": str(p["no"]), "reason": why})
            continue
        gone: list[tuple[str, str]] = []
        for invoice_no in [
            str(r[0])
            for r in db.execute(
                text(
                    "select a.invoice_no from payment_allocation a join invoice i on i.no = a.invoice_no "
                    "where a.payment_no = :p and i.type = 'invoice'"
                ),
                {"p": p["no"]},
            )
        ]:
            why = invoice_problem(db, invoice_no, run["run_date"], window, ignore_window=True, ignore_run=run_no)
            if why:
                gone.append((invoice_no, why))
        if gone:
            for invoice_no, why in gone:
                _remove_invoice(db, run_no, str(p["no"]), invoice_no, why, actor)
                removed.append({"item": invoice_no, "reason": why})
            _rebuild_payment(db, run_no, str(p["no"]), actor)
    _after_shrink(db, run_no, actor)
    return removed


def _remove_invoice(db: Session, run_no: str, pay_no: str, invoice_no: str, why: str, actor: Actor) -> None:
    db.execute(
        text("delete from payment_allocation where payment_no = :p and invoice_no = :i"),
        {"p": pay_no, "i": invoice_no},
    )
    db.execute(
        text("update invoice set in_run = null where no = :n and in_run = :r"),
        {"n": invoice_no, "r": run_no},
    )
    audit.record(
        db, actor, "payment_run.item_removed", "payment_run", run_no, after={"item": invoice_no, "reason": why}
    )


def _rebuild_payment(db: Session, run_no: str, pay_no: str, actor: Actor, *, preview_tds: bool = False) -> None:
    pay = db.execute(text("select * from payment where no = :p"), {"p": pay_no}).mappings().first()
    if pay is None:
        return
    invoices = [
        str(r[0])
        for r in db.execute(
            text(
                "select a.invoice_no from payment_allocation a join invoice i on i.no = a.invoice_no "
                "where a.payment_no = :p and i.type = 'invoice' order by a.invoice_no"
            ),
            {"p": pay_no},
        )
    ]
    if not invoices:
        _remove_payment(db, run_no, pay_no, "nothing was left to pay", actor)
        return
    run = db.execute(text("select run_date from payment_run where no = :r"), {"r": run_no}).mappings().one()
    db.execute(text("delete from payment_allocation where payment_no = :p"), {"p": pay_no})
    cash = D(0)
    tds_total = D(0)
    interest = D(0)
    for no in invoices:
        p = payment.payable(db, no, run["run_date"], preview_tds=preview_tds)
        cash_part = max(p.total - p.tds - p.advance - p.discount, D(0))
        db.execute(
            text("insert into payment_allocation (payment_no, invoice_no, amount, discount) values (:p, :i, :a, :d)"),
            {"p": pay_no, "i": no, "a": p.total - p.tds - p.advance, "d": p.discount},
        )
        cash += cash_part
        tds_total += p.tds
        interest += p.interest
    notes = payment._approved_notes(db, str(pay["supplier_code"]), set(invoices))  # noqa: SLF001
    used, left = rules.offset(cash, notes)
    for note_no, amount in used:
        db.execute(
            text("insert into payment_allocation (payment_no, invoice_no, amount) values (:p, :i, :a)"),
            {"p": pay_no, "i": note_no, "a": -amount},
        )
    out = _left_out_of(db, run_no)
    debits = [d for d in payment.supplier_debits(db, str(pay["supplier_code"]), set(invoices)) if d[0] not in out]
    _allocate_debits(db, pay_no, debits)
    amount = left + interest + sum((left_ for _, left_ in debits), D(0))
    if amount < 0:
        amount = D(0)
    db.execute(
        text(
            "update payment set amount = :a, tds_amount = :t, msme_interest = :i, mode = :m, reference = :r "
            "where no = :p"
        ),
        {
            "a": amount, "t": tds_total, "i": interest, "r": ", ".join(invoices)[:200],
            "m": _mode(amount, settings.number(db, "rtgs_from", "200000.00")), "p": pay_no,
        },
    )  # fmt: skip


def take_out_supplier(db: Session, supplier: str, actor: Actor, why: str) -> list[str]:
    """A supplier's bank account changed: its payments leave the runs they wait in, and a made file is voided."""
    runs = [
        str(r[0])
        for r in db.execute(
            text(
                "select distinct run_no from payment p join payment_run r on r.no = p.run_no "
                "where p.supplier_code = :s and r.status = any(:open) order by run_no"
            ),
            {"s": supplier, "open": list(OPEN_RUN)},
        )
    ]
    for run_no in runs:
        for pay_no in [
            str(r[0])
            for r in db.execute(
                text("select no from payment where run_no = :r and supplier_code = :s"), {"r": run_no, "s": supplier}
            )
        ]:
            _remove_payment(db, run_no, pay_no, why, actor)
    audit.record(db, actor, "payment_run.supplier_removed", "supplier", supplier, after={"runs": runs}, reason=why)
    return runs


def lapse(db: Session, today: date) -> list[str]:
    """The daily job: a run not filed on its date is cancelled (18:30 IST), with its items due again (OP-19)."""
    runs = [
        str(r[0])
        for r in db.execute(
            text("select no from payment_run where status in ('proposed', 'approved') and run_date <= :d order by no"),
            {"d": today},
        )
    ]
    for run_no in runs:
        cancel(db, run_no, None, "not filed on its date", _system=True)
        audit.record(
            db, audit.SYSTEM, "payment_run.lapse", "payment_run", run_no, after={"status": "cancelled"},
            reason="not filed on its date",
        )  # fmt: skip
    db.commit()
    return runs


# ---- approval, with the code ------------------------------------------------------------------


def _current_step(db: Session, run_no: str) -> dict[str, Any] | None:
    row = (
        db.execute(
            text("select * from payment_run_approval where run_no = :r and approved_by is null order by step limit 1"),
            {"r": run_no},
        )
        .mappings()
        .first()
    )
    return dict(row) if row else None


def _is_step_person(db: Session, step: dict[str, Any], user_id: int) -> bool:
    me = org_code_of(db, user_id)
    if me is None:
        return False
    return me in {step["approver"], step["delegate"]}


def _not_twice(db: Session, run: Any, step: int, user_id: int) -> None:
    """A later step is never decided by the person who made the run or who decided an earlier step (11 Dec)."""
    if step == 1:
        return
    me = org_code_of(db, user_id)
    earlier = {
        str(r[0])
        for r in db.execute(
            text("select approved_by from payment_run_approval where run_no = :r and step < :s"),
            {"r": run["no"], "s": step},
        )
    }
    if str(run["proposed_by"]) == str(user_id) or me in earlier:
        raise InvoiceError(
            "segregation of duties: a later step of a run needs someone who did not make it or approve it"
        )


def _approver_name(db: Session, step: dict[str, Any], on: date) -> str:
    who = step["approver"]
    delegate = step["delegate"] or approval_rules.deputy_on(db, str(who), on)
    return name_of(db, str(delegate or who))


def send_code(db: Session, run_no: str, user_id: int) -> str:
    """Email the code for the current step to the person acting on it (12.1.3)."""
    run = db.execute(text("select * from payment_run where no = :r"), {"r": run_no}).mappings().first()
    if run is None:
        raise InvoiceError(f"{run_no} does not exist")
    if run["status"] != "proposed":
        raise InvoiceError(f"{run_no} is {run['status']}, not waiting for approval")
    if awaiting_review(dict(run)):
        raise InvoiceError("this run waits for Finance to review it and send it for approval")
    step = _current_step(db, run_no)
    if step is None:
        raise InvoiceError(f"{run_no} has no step waiting for a decision")
    if not _is_step_person(db, step, user_id):
        raise InvoiceError(f"this run waits for {_approver_name(db, step, run['run_date'])}")
    ref = _code_ref(run_no, int(step["step"]), D(run["total"]))
    try:
        address = otp.OneTimeCodes("payment_run").issue(
            db, ref, user_id, subject=f"Your code to approve payment run {run_no}"
        )
    except otp.CodeError as exc:
        raise InvoiceError(str(exc)) from None
    masked = address[:2] + "***@" + address.split("@")[-1] if "@" in address else address
    return masked


def _code_ref(run_no: str, step: int, total: Decimal) -> str:
    return f"{run_no}:{step}:{int((total * 100).to_integral_value())}"


def needs_signoff_code(db: Session, run: dict[str, Any]) -> bool:
    return (
        run["proposed_by"] == AUTOMATIC.id
        or single_signer(db)
        or otp.needed(db, D(run["total"]), "payment_run_otp_above")
    )


def approve_step(db: Session, run_no: str, user_id: int, code: str | None, note: str | None = None) -> dict[str, Any]:
    """The person the rule names for the current step approves it, with the code when the setting asks for one."""
    run = db.execute(text("select * from payment_run where no = :r for update"), {"r": run_no}).mappings().first()
    if run is None:
        raise InvoiceError(f"{run_no} does not exist")
    if run["status"] != "proposed":
        raise InvoiceError(f"{run_no} is {run['status']}, not waiting for approval")
    if awaiting_review(dict(run)):
        raise InvoiceError("this run waits for Finance to review it and send it for approval")
    if run["run_date"] < business_today():
        raise InvoiceError("a run cannot be approved after its date; plan it again")
    step = _current_step(db, run_no)
    if step is None:
        raise InvoiceError(f"{run_no} has no step waiting for a decision")
    if not _is_step_person(db, step, user_id):
        raise InvoiceError(f"this run waits for {_approver_name(db, step, run['run_date'])}")
    _not_twice(db, run, int(step["step"]), user_id)
    recheck(db, run_no, user(user_id))
    run = db.execute(text("select * from payment_run where no = :r"), {"r": run_no}).mappings().one()
    if run["status"] == "cancelled":
        raise InvoiceError(f"{run_no} is cancelled: nothing was left to pay")
    _sod_at_approval(db, run_no)
    from p2p.invoices import bank_cooling  # noqa: PLC0415 - it reads the supplier records, which import this module

    bank_cooling.require_checked(db, run_no)
    code_id = None
    if needs_signoff_code(db, dict(run)):
        ref = _code_ref(run_no, int(step["step"]), D(run["total"]))
        try:
            otp.OneTimeCodes("payment_run").verify(db, ref, user_id, code)
        except otp.CodeError as exc:
            raise InvoiceError(str(exc)) from None
        code_id = db.execute(
            text(
                "select max(id) from one_time_code where purpose = 'payment_run' and ref = :r and user_id = :u "
                "and status = 'used'"
            ),
            {"r": ref, "u": user_id},
        ).scalar()
    db.execute(
        text(
            "update payment_run_approval set approved_by = :u, approved_at = now(), code_id = :c "
            "where run_no = :r and step = :s"
        ),
        {"u": org_code_of(db, user_id), "c": code_id, "r": run_no, "s": step["step"]},
    )
    audit.record(
        db, user(user_id), "payment_run.step_approved", "payment_run", run_no,
        after={"step": step["step"], "role": step["role"], "code": code_id is not None}
        | ({"single_signer": True} if single_signer(db) else {}), reason=note,
    )  # fmt: skip
    nxt = _current_step(db, run_no)
    if nxt is not None:
        db.commit()
        return {"status": "proposed", "step": step["step"], "next": nxt["approver"]}
    db.execute(
        text("update payment_run set status = 'approved', approved_by = :u, approved_at = now() where no = :r"),
        {"u": org_code_of(db, user_id), "r": run_no},
    )
    if run["proposal_id"] is not None:
        db.execute(
            text(
                "update proposal set status = 'approved', decided_by = :u, decided_at = now(), decision_note = :n "
                "where id = :p and status = 'pending'"
            ),
            {"u": user_id, "n": note, "p": run["proposal_id"]},
        )
        audit.record(db, user(user_id), "proposal.approved", "proposal", run["proposal_id"], reason=note)
    audit.record(
        db, user(user_id), "payment_run.approve", "payment_run", run_no,
        before={"status": "proposed"}, after={"status": "approved"}, reason=note,
    )  # fmt: skip
    _log_shared(db, run_no, run["run_date"], user(user_id))
    db.commit()
    return {"status": "approved", "step": step["step"], "next": None}


def _sod_at_approval(db: Session, run_no: str) -> None:
    """The facts may have changed: every item still needs a signer free of its duties, and no signer a blocked one
    (12.1.4, owner 12 Dec)."""
    run_date = db.execute(text("select run_date from payment_run where no = :r"), {"r": run_no}).scalar_one()
    rules = sod_rules.rules_on(db, run_date)
    steps = _run_steps(db, run_no)
    bad = [f"{item}: {why}" for *_, item, people in _items(db, run_no) if (why := _verdict(db, people, steps, rules))]
    if bad:
        raise InvoiceError(
            "segregation of duties: " + "; ".join(bad[:5]) + (f" and {len(bad) - 5} more" if len(bad) > 5 else "")
        )


def reject(db: Session, run_no: str, user_id: int, reason: str) -> None:
    """A step person rejects the run, with a reason: the run is cancelled and its items are due again."""
    if not reason.strip():
        raise InvoiceError("a reason is required to reject a run")
    run = db.execute(text("select * from payment_run where no = :r for update"), {"r": run_no}).mappings().first()
    if run is None:
        raise InvoiceError(f"{run_no} does not exist")
    if run["status"] != "proposed":
        raise InvoiceError(f"{run_no} is {run['status']}, not waiting for approval")
    step = _current_step(db, run_no)
    if step is None or not _is_step_person(db, step, user_id):
        who = _approver_name(db, step, run["run_date"]) if step else "nobody"
        raise InvoiceError(f"this run waits for {who}")
    cancel(db, run_no, user_id, reason)
    if run["proposal_id"] is not None:
        db.execute(
            text(
                "update proposal set status = 'rejected', decided_by = :u, decided_at = now(), decision_note = :w "
                "where id = :p"
            ),
            {"u": user_id, "w": reason, "p": run["proposal_id"]},
        )
        audit.record(db, user(user_id), "proposal.rejected", "proposal", run["proposal_id"], reason=reason)
    audit.record(db, user(user_id), "payment_run.reject", "payment_run", run_no, reason=reason)
    db.commit()


# ---- the bank file ---------------------------------------------------------------------------


def generate_file(db: Session, run_no: str, user_id: int) -> str:
    """The bank instruction for an approved run, after every item is checked again: exactly what is left."""
    run = db.execute(text("select * from payment_run where no = :n for update"), {"n": run_no}).mappings().first()
    if run is None:
        raise InvoiceError(f"{run_no} does not exist")
    if run["status"] != "approved":
        raise InvoiceError(f"{run_no} is {run['status']}; a file is made only for an approved run")
    if business_today() > run["run_date"]:
        raise InvoiceError("a run cannot be filed after its date")
    recheck(db, run_no, user(user_id))
    # the facts may have changed since the last signature: each item still needs a signer free of its duties
    _drop_unpaid(db, run_no, _run_steps(db, run_no, signed_only=True), user(user_id))
    run = db.execute(text("select * from payment_run where no = :n"), {"n": run_no}).mappings().one()
    if run["status"] == "cancelled":
        raise InvoiceError(f"{run_no} is cancelled: nothing was left to pay")
    from p2p.invoices import bank_cooling, settlement  # noqa: PLC0415 - these build on this module

    bank_cooling.require_checked(db, run_no)
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(FILE_HEADER)

    filer = org_code_of(db, user_id)
    zero: list[str] = []
    for p in db.execute(text("select * from payment where run_no = :n order by no"), {"n": run_no}).mappings():
        settlement.invoice_approver_ok(db, p["no"], user_id, filer)
        if D(p["amount"]) <= 0:
            zero.append(str(p["no"]))
            continue
        bank = db.execute(
            text(
                "select b.account_no, b.ifsc, coalesce(s.trade_name, s.legal_name) from supplier_bank_account b "
                "join supplier s on s.code = b.supplier_code where b.supplier_code = :c and coalesce(b.verified, false) "
                "order by b.verified_on desc nulls last limit 1"
            ),
            {"c": p["supplier_code"]},
        ).first()
        if bank is None:
            raise InvoiceError(f"{p['supplier_code']} has no verified bank account, so it cannot be paid")
        writer.writerow([p["no"], bank[2], bank[0], bank[1], p["amount"], p["mode"].upper(), p["reference"]])
    text_ = out.getvalue()
    db.execute(
        text("update payment_run set status = 'file_generated', file_text = :f, file_hash = :h where no = :n"),
        {"f": text_, "h": hashlib.sha256(text_.encode()).hexdigest(), "n": run_no},
    )
    db.execute(text("update payment set status = 'in_file' where run_no = :n and amount > 0"), {"n": run_no})
    for pay_no in zero:
        settlement.settle_zero(db, pay_no, user(user_id))
    audit.record(
        db, user(user_id), "payment_run.file", "payment_run", run_no,
        after={"lines": text_.count("\n") - 1, "hash": hashlib.sha256(text_.encode()).hexdigest()[:12]},
    )  # fmt: skip
    db.commit()
    return text_


CANCEL_FILE = "payment_run.cancel_file"


def _file_cancel_problem(db: Session, run: dict[str, Any]) -> str | None:
    """Why this run's file cannot be taken back, or None: only while the bank has been told of no payment in it."""
    if run["status"] != "file_generated":
        return f"{run['no']} is {run['status']}; only a run with a bank file made can have its file taken back"
    states = db.execute(
        text("select status from payment where run_no = :r and amount > 0"), {"r": run["no"]}
    ).scalars().all()  # fmt: skip
    started = sorted({str(s) for s in states if s != "in_file"})
    if started:
        return (
            f"{run['no']} has payments already {', '.join(started)}: a file is taken back only before any is recorded"
        )
    return None


def file_take_back_waiting(db: Session, run_no: str) -> str | None:
    """The reason of the take-back of this run's bank file that still waits for a second person, or None."""
    return db.execute(
        text(
            "select payload->>'reason' from proposal where action = :a and status = 'pending' and payload->>'run_no' = :r"
        ),
        {"a": CANCEL_FILE, "r": run_no},
    ).scalar()


def request_cancel_file(db: Session, run_no: str, reason: str, user_id: int, *, tenant: str | None = None) -> int:
    """Ask for a bank file to be taken back (it was wrong, never sent or refused by the bank). The file may already have
    reached the bank, so a second person decides (rule 5); the payments then wait in the approved run again."""
    if not reason.strip():
        raise InvoiceError("a reason is needed")
    run = db.execute(text("select * from payment_run where no = :r"), {"r": run_no}).mappings().first()
    if run is None:
        raise InvoiceError(f"{run_no} does not exist")
    if problem := _file_cancel_problem(db, dict(run)):
        raise InvoiceError(problem)
    if file_take_back_waiting(db, run_no) is not None:
        raise InvoiceError(f"taking back the file of {run_no} is already waiting for approval")
    late = (
        " After the run date it can no longer be filed again and will lapse."
        if business_today() > run["run_date"]
        else ""
    )
    return proposals.propose(
        db,
        user(user_id),
        action=CANCEL_FILE,
        summary=f"Take back the bank file of {run_no} ({format_inr(D(run['total']))}): {reason.strip()}.{late}",
        payload={
            "run_no": run_no,
            "reason": reason.strip(),
            "asked_by": str(user_id),
            **({"tenant": tenant} if tenant else {}),
        },
        required_permission="payment.approve",
        risk="high",
    )


@proposals.executor(CANCEL_FILE)
def _cancel_file(db: Session, payload: dict[str, Any], actor: Actor) -> dict[str, Any]:
    """Re-check under the run's lock, then take the file back: the run is approved again with no file."""
    run_no = str(payload["run_no"])
    run = db.execute(text("select * from payment_run where no = :r for update"), {"r": run_no}).mappings().first()
    if run is None:
        raise InvoiceError(f"{run_no} does not exist")
    if problem := _file_cancel_problem(db, dict(run)):
        raise InvoiceError(problem)
    db.execute(text("update payment set status = 'planned' where run_no = :r and status = 'in_file'"), {"r": run_no})
    db.execute(
        text("update payment_run set status = 'approved', file_text = null, file_hash = null where no = :r"),
        {"r": run_no},
    )
    audit.record(
        db, actor, "payment_run.cancel_file", "payment_run", run_no,
        before={"status": "file_generated", "file_hash": run["file_hash"]}, after={"status": "approved"},
        reason=str(payload.get("reason") or ""),
    )  # fmt: skip
    return {"run": run_no, "status": "approved"}


@proposals.guard(CANCEL_FILE)
def _check_cancel_file(db: Session, payload: dict[str, Any], actor: Actor) -> None:
    if actor.kind != "user":
        raise permissions.PermissionDenied("only a person approves taking back a bank file")
    if str(payload.get("asked_by") or "") == actor.id:
        raise permissions.PermissionDenied("segregation of duties: the person who asked cannot also approve it")


def after_credit_note(db: Session, note_no: str, actor: Actor, tenant: str | None) -> list[str]:
    """A credit note was approved: the supplier's payment in the earliest run not yet filed is worked out again with it
    (the run's total only falls), and Finance is told. A run already filed is not changed; Finance is told it will be
    netted at the next run. Returns the runs changed. The caller commits."""
    note = db.execute(text("select supplier_code, total from invoice where no = :n"), {"n": note_no}).first()
    if note is None:
        return []
    supplier = str(note[0])
    open_runs = db.execute(
        text(
            "select distinct r.no, r.run_date, r.status, r.proposed_by from payment_run r "
            "join payment p on p.run_no = r.no where p.supplier_code = :s and p.type = 'invoice' "
            "and r.status = any(:st) order by r.run_date, r.no"
        ),
        {"s": supplier, "st": ["proposed", "approved", "file_generated"]},
    ).mappings().all()  # fmt: skip
    changed: list[str] = []
    netted = False
    for run in open_runs:
        run_no = str(run["no"])
        if run["status"] == "file_generated" or netted:
            words = "its bank file is made, so the credit note is netted at the next run"
            if run["status"] != "file_generated":
                words = "the credit note is netted in an earlier run of this supplier"
            summary = f"Credit note {note_no} was approved after {run_no} was proposed: {words}."
        else:
            before = D(db.execute(text("select total from payment_run where no = :r"), {"r": run_no}).scalar_one())
            for pay_no in db.execute(
                text("select no from payment where run_no = :r and supplier_code = :s and type = 'invoice' and status = 'planned'"),
                {"r": run_no, "s": supplier},
            ).scalars().all():  # fmt: skip
                _rebuild_payment(db, run_no, str(pay_no), actor, preview_tds=run["proposed_by"] == AUTOMATIC.id)
            _after_shrink(db, run_no, actor)
            after = D(db.execute(text("select total from payment_run where no = :r"), {"r": run_no}).scalar_one())
            if after >= before:
                continue
            netted = True
            changed.append(run_no)
            summary = (
                f"Credit note {note_no} was approved after {run_no} was proposed: the run is now {format_inr(after)} "
                f"(was {format_inr(before)})."
            )
            audit.record(
                db, actor, "payment_run.credit_netted", "payment_run", run_no,
                before={"total": before}, after={"total": after, "credit_note": note_no}, reason=summary,
            )  # fmt: skip
        if tenant:
            _notify_finance(db, tenant, run_no, summary)
    return changed


def run_page(db: Session, run_no: str) -> dict[str, Any]:
    """The run's steps and whether the caller may decide the current one."""
    run = db.execute(text("select * from payment_run where no = :n"), {"n": run_no}).mappings().first()
    if run is None:
        raise InvoiceError(f"{run_no} does not exist")
    steps = [
        {
            "step": r["step"], "role": r["role"], "approver": r["approver"], "delegate": r["delegate"],
            "name": name_of(db, str(r["delegate"] or r["approver"])), "approved_at": r["approved_at"],
        }
        for r in db.execute(
            text("select * from payment_run_approval where run_no = :n order by step"), {"n": run_no}
        ).mappings()
    ]  # fmt: skip
    return {"steps": steps, "current": _current_step(db, run_no)}


# A proposal ended outside the run page (rejected or expired) still cancels its run (block 9's closer hook).
@proposals.closer("payment_run.approve")
def _end_run(db: Session, proposal_id: int, payload: dict[str, Any], actor: Actor) -> None:
    run_no = str(payload.get("run_no"))
    row = db.execute(text("select status from payment_run where no = :r"), {"r": run_no}).first()
    if row is not None and row[0] in ("proposed", "approved"):
        cancel(db, run_no, None, f"the proposal ended: {actor.kind}", _system=True)
        db.commit()
