"""The exceptions screen: one list of everything that is stuck and needs a person, so nothing waits silently.

Each row says what is stuck, why in plain words, who must act, what they do next, and for how many working days it has
waited. The rows come from the services that already know each case (invoice blocks, goods received without an order,
services to confirm, proposals, approvals past their reminder, the buyer's supplier alerts, the cases a change in
the ERP's demand left for the buyer or the store, and supply promised too late for a need); nothing is written here.
A person sees the rows their roles may see, and the ones where they are the person named; the administrator sees them all,
read only.
"""

from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from functools import partial
from typing import Any, Literal
from urllib.parse import quote, urlencode

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.ai_steps import need_check_note
from p2p.approvals import budget_periods
from p2p.approvals.workflow import name_of, org_code_of
from p2p.formulas import matching
from p2p.formulas.calendar import IST, BusinessCalendar, business_now
from p2p.formulas.invoice_holds import WAITING_WORDS
from p2p.formulas.kpis import working_days_between
from p2p.formulas.money import format_inr, format_qty
from p2p.formulas.payment import bank_return_reason
from p2p.formulas.words import count, job_name, place_words, unit_words
from p2p.invoices import reconciliation, release
from p2p.invoices.service import READ_PERMISSIONS, asked_or_confirmed
from p2p.orders import document as po_document
from p2p.orders.workflow import NO_APPROVER
from p2p.platform import alerts, permissions, settings
from p2p.platform.rows import rows as _rows
from p2p.receiving import goods, services, unordered
from p2p.requests import demand_cases, demand_list, shortage_cases, supply_cases

KINDS: dict[str, str] = {
    "invoice": "Invoices blocked",
    "invoice_authorise": "Bills without an order waiting",
    "invoice_approve": "Bills without an order waiting",
    "invoice_sender_check": "Invoice mail not read",
    "unordered": "Goods received without an order",
    "service": "Services not confirmed",
    "approval": "Approvals past their reminder",
    "proposal": "Decisions waiting",
    "supplier": "Suppliers to chase",
    "order": "Orders nobody may approve",
    "consolidated_source": "Consolidated orders waiting",
    "demand": "Demand changes to act on",
    "late_supply": "Supply promised too late",
    "ai_handover": "AI work handed to a person",
    "autopilot_stop": "Stopped by the Autopilot",
    "rfq_no_response": "Quotation requests closed short",
    "quote_sender_check": "Supplier replies not read",
    "quote_expired": "Quotes expired before the order",
    "path_case": "Contract above the market: path A or B",
    "source_again": "Orders a supplier declined: source again",
    "po_ack_overdue": "Orders not acknowledged after the reminders",
    "supplier_ack_confirm": "Acknowledgements to record",
    "supplier_sender_check": "Supplier order emails not read",
    "blocked_supplier_orders": "Open orders of a blocked supplier",
    "receipt_excess": "Goods above an order",
    "return_outcome": "Returns to decide",
    "inspection": "Receipts to inspect",
    "return_draft": "Returns to dispatch",
    "email_failed": "Emails that could not be sent",
    "held_stock": "Held stock to decide",
    "job_failed": "Background jobs that failed",
    "payment_failed": "Payments the bank returned",
    "payment_left_out": "Payments left out of a run",
    "tds_to_confirm": "Tax at source to confirm",
    "payment_unsettled": "Payments recorded, not settled",
    "advance_unused": "Advances paid and not used",
    "bank_line": "Bank lines to confirm",
    "statement_difference": "Supplier statement differences",
    "msme_deadline": "Small-supplier invoices near their deadline",
    # WP11: the planning signals and the monitoring items (agents/triggers.py, agents/monitoring.py)
    "po_late": "Orders supplying the plan are late",
    "plan_changed": "The ERP plan changed",
    "below_level": "Items at their reorder level",
    "need_at_risk": "Need dates that have arrived uncovered",
    "stock_check_unconfirmed": "Stock checks not confirmed",
    "stock_discrepancy": "Stock found less than the books",
    "draft_request": "Draft requests not submitted",
    "emergency_request": "Emergency requests to buy",
    "unpriced_shortage": "Shortages with no price",
    "shortage_dropped": "Shortages with no stock check",
}
AREAS: dict[str, str] = {
    "planning": "Planning", "buying": "Buying", "suppliers": "Suppliers",
    "receiving": "Receiving", "invoices": "Invoices", "payments": "Payments",
}  # fmt: skip
AREA_KINDS: dict[str, tuple[str, ...]] = {
    "planning": ("approval", "demand", "plan_changed", "below_level", "need_at_risk", "stock_check_unconfirmed",
                 "draft_request", "job_failed", "unpriced_shortage", "shortage_dropped"),
    "buying": ("proposal", "order", "consolidated_source", "ai_handover", "autopilot_stop", "rfq_no_response",
               "quote_sender_check", "quote_expired", "path_case", "source_again", "email_failed", "emergency_request"),
    "suppliers": ("supplier", "late_supply", "po_late", "po_ack_overdue", "supplier_ack_confirm", "supplier_sender_check",
                  "blocked_supplier_orders"),
    "receiving": ("unordered", "receipt_excess", "return_outcome", "inspection", "return_draft", "held_stock",
                  "stock_discrepancy"),
    "invoices": ("invoice", "invoice_authorise", "invoice_approve", "invoice_sender_check", "service"),
    "payments": ("payment_failed", "payment_left_out", "tds_to_confirm", "payment_unsettled", "advance_unused",
                 "bank_line", "statement_difference", "msme_deadline"),
}  # fmt: skip
AREA_BY_KIND = {kind: area for area, kinds in AREA_KINDS.items() for kind in kinds}
PARTY_BY_KIND: dict[str, Literal["supplier", "bank"]] = {
    "po_late": "supplier",
    "late_supply": "supplier",
    "payment_failed": "bank",
}
CASE_ACTIONS = {
    "approval": "Approve", "proposal": "Decide", "late_supply": "Ask to expedite", "po_late": "Send reminder",
    "po_ack_overdue": "Send reminder", "invoice_approve": "Approve", "invoice_authorise": "Authorise",
    "invoice": "Review invoice", "invoice_sender_check": "Read email", "service": "Confirm service",
    "receipt_excess": "Decide excess", "return_outcome": "Decide return", "inspection": "Inspect",
    "return_draft": "Dispatch return", "held_stock": "Review hold", "stock_discrepancy": "Check stock",
    "payment_failed": "Pay", "payment_left_out": "Review payment run", "tds_to_confirm": "Confirm tax",
    "payment_unsettled": "Check settlement", "advance_unused": "Recover advance",
    "bank_line": "Match bank line", "statement_difference": "Explain differences", "msme_deadline": "Plan the payment",
    "rfq_no_response": "Review replies", "quote_sender_check": "Check sender", "quote_expired": "Renew quote",
    "path_case": "Choose buying route", "source_again": "Source again", "supplier_ack_confirm": "Record acknowledgement",
    "supplier_sender_check": "Check sender", "blocked_supplier_orders": "Review orders", "order": "Review order", "consolidated_source": "Review order",
    "demand": "Review change", "plan_changed": "Review plan", "below_level": "Review stock",
    "need_at_risk": "Review shortage", "stock_check_unconfirmed": "Confirm stock check", "draft_request": "Submit request",
    "email_failed": "Review email", "job_failed": "Review job", "ai_handover": "Review handover",
    "autopilot_stop": "Review stop", "emergency_request": "Buy now", "unpriced_shortage": "Raise request",
    "shortage_dropped": "Check stock",
}  # fmt: skip
SOURCING_NEXT: dict[str, tuple[str, str]] = {  # task kind (block 6): the permission that acts, next step
    "rfq_no_response": (
        "rfq.create",
        "Extend the closing date, select from the quotes received with a reason, or change the lines' route",
    ),
    "quote_sender_check": (
        "rfq.create",
        "Ask the supplier to send from its registered address, or register the contact through supplier records",
    ),
    "quote_expired": ("rfq.create", "Ask for a renewed price, or select another valid quote with a reason"),
    "path_case": ("rfq.create", "Choose path A (buy on the contract, with a reason) or B (ask for quotes)"),
    "source_again": (
        "rfq.create",
        "Select another quote on the quotation request, or ask for quotations again from the request",
    ),
}
ORDER_NEXT: dict[str, tuple[str, str]] = {  # task kind (block 8): the permission that acts, next step
    "po_ack_overdue": (
        "po.send",
        "Call the supplier, record its acknowledgement with a note, send the order again, or cancel it",
    ),
    "supplier_ack_confirm": (
        "po.send",
        "Read the supplier's email and record its acknowledgement of that version, or ask it to accept from the link",
    ),
    "supplier_sender_check": (
        "po.send",
        "Ask the supplier to write from its registered address, or register the contact through supplier records",
    ),
    "blocked_supplier_orders": (
        "po.send",
        "Decide for each open order: keep it with the supplier's agreement, move the line to another supplier, or cancel it",
    ),
}

AP = ("AP", "invoice.match", "Ask the supplier for a corrected invoice")
RECEIPT_NEXT: dict[str, tuple[str, str]] = {  # task kind (block 9): the permission that acts, next step
    "receipt_excess": ("po.create", "Accept them by revising the order, or return them"),
    "return_outcome": ("po.create", "Agree with the supplier whether the goods will be replaced"),
}
INVOICE_NEXT: dict[str, tuple[str, str, str]] = {  # the block reason: owner, the permission that acts, next step
    matching.PRICE: (
        "AP",
        "invoice.match",
        "Ask the supplier for a credit note or a corrected invoice, or ask for a release",
    ),
    matching.QTY: (
        "AP",
        "invoice.match",
        "Match again once the goods are received, or ask the supplier for a credit note",
    ),
    matching.IRN: AP,
    matching.GSTIN: AP,
    matching.TAX: AP,
    matching.TAX_HEAD: AP,
    matching.GST: AP,
    matching.ARITH: AP,
}
RELEASE = (
    "Finance or an approver (not who entered the invoice, asked for it or confirmed it)",
    "invoice.approve",
    "Approve or reject the release on Approvals",
)
OWN_ROWS = {unordered.ACTION, "invoice.release_block"}  # proposals shown on their own document's row
BUYER_ALERTS: dict[str, tuple[str, str]] = {  # alert rule: the permission that acts, next step
    "rfq_no_quotes": ("rfq.create", "Remind the suppliers, or ask more suppliers to quote"),
    "po_not_acknowledged": ("po.send", "Ask the supplier to acknowledge the order"),
    "late_delivery": ("po.create", "Chase the supplier for a delivery date"),
}


@dataclass(frozen=True)
class Stuck:
    kind: str
    ref: str
    link: str
    reason: str
    owner: str
    next_step: str
    since: date
    amount: Decimal | None = None
    act: str | None = None  # the permission of who acts; None when only the named people act
    people: frozenset[str] = frozenset()  # the people (org codes) named to act
    see: tuple[str, ...] = ()  # permissions that let someone see the row (besides the people named)
    hidden_from: tuple[
        str, ...
    ] = ()  # permissions whose holders do not see the row (the administrator's overview still does)
    not_by: frozenset[str] = frozenset()  # logins that may not act on it (segregation of duties)
    check: Callable[[int], bool] | None = None  # a further test of whether a login may act
    case: dict[str, Any] | None = None  # a case the row's screen closes (a demand change): its task and outcomes
    task_id: int | None = None  # the task this row already is (block 11: each stuck item is one case)
    calm: bool = False  # nothing is wrong, something is awaited (goods): shown in a neutral tone, whatever its age
    case_key: str | None = None  # the one open case per key (`<kind>:<ref>`, `job:<id>`, `email:<task id>`)
    title: str | None = None
    waiting_for: str | None = None
    subject: str | None = None
    refusal: Callable[[int], str | None] | None = None  # a service's eligibility check, with the reason
    party: Literal["internal", "supplier", "bank"] | None = None
    action_label: str | None = None
    record_no: str | None = None
    record_link: str | None = None
    action_link: str | None = None
    short_title: str | None = None
    issue: str | None = None


def _day(ts: Any) -> date:
    return ts.astimezone(IST).date() if isinstance(ts, datetime) else ts


def _not_asked_by(db: Session, invoice_no: str, user_id: int) -> bool:
    return not asked_or_confirmed(db, invoice_no, user_id)


def _not_received_by(db: Session, received_by: str | None, user_id: int) -> bool:
    return org_code_of(db, user_id) != received_by


# ---- the sources ------------------------------------------------------------------------------


def _goods_wait(db: Session, invoice_no: str) -> str | None:
    """The next step when the invoice's diagnosis says the goods are all that is missing (the Invoices screen's own
    reading); None for any other hold."""
    from p2p.agents import invoice_exceptions  # noqa: PLC0415 - the agents build on the platform

    found = invoice_exceptions.diagnose(db, invoice_no)
    return invoice_exceptions.NEXT_ACTION[found.fix] if found is not None and found.waiting else None


def _invoices(db: Session) -> Iterator[Stuck]:
    rows = _rows(
        db,
        "select i.no, i.supplier_invoice_no, i.total, i.received_on, i.block_reason, i.entered_by, "
        "coalesce(s.trade_name, s.legal_name) as supplier, "
        "(select array_agg(distinct r) from match_result m, unnest(coalesce(m.reasons, array[m.reason_codes])) r "
        " where m.invoice_no = i.no and m.result = 'blocked' and m.resolved_at is null) as reasons, "
        "(select min(l.po_no) from invoice_line l where l.invoice_no = i.no) as po_no, "
        "p.payload as release, p.proposed_by_id as asker, p.required_permission "
        "from invoice i left join proposal p on p.action = 'invoice.release_block' and p.status = 'pending' "
        "and p.payload->>'invoice' = i.no "
        "left join supplier s on s.code = i.supplier_code "
        "where i.type = 'invoice' and i.status = 'blocked' and i.payment_block <> 'duplicate'",
    )
    for r in rows:
        no, see = r["no"], ("invoice.view", "invoice.match", "invoice.approve")
        reason = r["block_reason"] or "Blocked by the match"
        amount = Decimal(r["total"])
        reasons = list(r["reasons"] or [])
        common = {
            "kind": "invoice", "ref": no, "link": f"#/invoices/{no}", "since": r["received_on"],
            "record_no": r["supplier_invoice_no"], "short_title": r["supplier"],
            "party": "supplier" if {matching.PRICE, matching.QTY}.intersection(reasons) else "internal",
        }  # fmt: skip
        if r["release"] is not None:
            payload = r["release"] if isinstance(r["release"], dict) else {}
            who = str(payload.get("approver") or "")
            waiting_for = str(payload.get("delegate") or who)
            person = (
                db.execute(text("select name, designation from org_user where code = :c"), {"c": waiting_for}).first()
                if waiting_for
                else None
            )
            owner = f"{person[1]}: {person[0]}" if person else RELEASE[0]
            not_by = {str(r["entered_by"])} if r["entered_by"] else set()
            if r["asker"] is not None:
                not_by.add(str(r["asker"]))
            yield Stuck(
                **common, reason=reason, owner=owner, next_step=RELEASE[2], amount=amount,
                act=r["required_permission"], see=see, people=frozenset({who}) if who else frozenset(),
                not_by=frozenset(not_by),
                waiting_for=str(person[0]) if person else RELEASE[0], action_label="Release or reject",
                refusal=partial(release.decision_refusal, db, payload),
            )  # fmt: skip
        elif matching.SERVICE in reasons:
            people = frozenset(
                str(c)
                for p in _rows(
                    db,
                    "select distinct q.requester, q.on_behalf_of from invoice_line il "
                    "join po_line pl on pl.po_no = il.po_no and pl.line_no = il.po_line_no "
                    "join po_line_source s on s.po_no = pl.po_no and s.po_line_no = pl.line_no "
                    "and s.status <> 'cancelled' join request q on q.no = s.request_no where il.invoice_no = :n",
                    n=no,
                )
                for c in (p["requester"], p["on_behalf_of"])
                if c
            )
            names = " or ".join(name_of(db, c) for c in sorted(people)) or "the requester"
            yield Stuck(
                **common, reason=reason, owner=f"Requester: {names}", amount=amount, people=people, see=see,
                action_label="Confirm service",
                next_step="Confirm the service that was done (Confirm services); the invoice is then matched again",
            )  # fmt: skip
        elif set(reasons) == {matching.QTY} and (wait := _goods_wait(db, no)):
            # waiting for goods is the Store's and the buyer's; Finance has nothing to do on it, so Finance never sees it here
            yield Stuck(
                **{**common, "link": f"#/purchase-orders/{quote(r['po_no'], safe='')}" if r["po_no"] else "#/receiving"},
                reason=f"{WAITING_WORDS}. {reason}", owner="Store", amount=amount, act="grn.create",
                see=("grn.create", "po.create"), hidden_from=READ_PERMISSIONS, next_step=wait, calm=True,
            )  # fmt: skip
        else:
            owner, act, step = INVOICE_NEXT.get(reasons[0] if reasons else "", AP)
            action = "Ask for a credit note" if matching.QTY in reasons and matching.PRICE not in reasons else None
            yield Stuck(**common, reason=reason, owner=owner, next_step=step, amount=amount, act=act, see=see,
                        action_label=action)  # fmt: skip


def _unordered(db: Session) -> Iterator[Stuck]:
    see = ("grn.create", unordered.APPROVE, "po.create")
    for r in unordered.listing(db, open_only=True):
        no, state, po = r["no"], r["status"], r["po_no"]
        reason = f"Goods received without an order from {r['supplier']} ({r['item_name']}): {r['reason']}"
        common = {
            "kind": "unordered",
            "ref": no,
            "link": "#/receive-without-order",
            "since": r["received_on"],
            "record_link": f"#/receive-without-order/{quote(no, safe='')}",
        }
        if state == "pending":
            yield Stuck(
                **common, reason=reason, owner="Approver", act=unordered.APPROVE, see=see,
                action_label="Approve",
                next_step="Approve the goods (the buyer then orders them) or reject them (they go back)",
                not_by=frozenset({str(r["posted_by"])}),
            )  # fmt: skip
        elif state == "approved":
            yield Stuck(
                **common, reason=reason + " (approved)", owner="Buyer (not who received the goods)", act="po.create",
                action_label="Make order",
                see=see, next_step="Raise the order after the fact at the price agreed with the supplier",
                check=partial(_not_received_by, db, r["received_by"]),
            )  # fmt: skip
        elif state == "rejected":
            yield Stuck(
                **common, reason=reason + " (rejected)", owner="Store", act="grn.create", see=see,
                action_label="Raise return",
                next_step="Send the goods back to the supplier and record the return",
            )  # fmt: skip
        elif r["po_status"] in goods.RECEIVABLE:
            yield Stuck(
                **common, reason=reason + f" (ordered on {po})", owner="Store", act="grn.create", see=see,
                action_label="Post receipt",
                next_step=f"Post the goods receipt on {po}",
            )  # fmt: skip
        else:
            yield Stuck(
                **common, reason=reason + f" (ordered on {po}, {r['po_status']})", owner="Buyer", act="po.send",
                action_label="Send order",
                see=see, next_step=f"Get {po} approved and sent; the store then receives the goods on it",
            )  # fmt: skip


def _receipts(db: Session) -> Iterator[Stuck]:
    """Receipts waiting for an inspection by someone other than the receiver (SEP-16), and draft returns to dispatch."""
    for r in _rows(
        db,
        "select g.no, g.po_no, g.location_code, g.received_by, (g.gate_entry_at at time zone 'Asia/Kolkata')::date as day "
        "from goods_receipt g where g.inspection_status = 'pending' and g.status = 'posted' order by g.no",
    ):
        name = po_document.delivery_place(db, str(r["location_code"]))[0]
        yield Stuck(
            "inspection", r["no"], f"#/receiving/{r['no']}",
            f"Receipt {r['no']} of {r['po_no']} at {name} has waited for its inspection since {r['day']:%d %b %Y}",
            "Quality", "Record what the inspection accepted and rejected", r["day"],
            act="grn.inspect", see=("grn.inspect", "grn.create"), check=partial(_not_received_by, db, r["received_by"]),
        )  # fmt: skip
    for r in _rows(
        db, "select no, supplier_code, reason, created_at from supplier_return where status = 'draft' order by no"
    ):
        supplier = db.execute(
            text("select coalesce(trade_name, legal_name) from supplier where code = :c"), {"c": r["supplier_code"]}
        ).scalar()
        yield Stuck(
            "return_draft", r["no"], f"#/returns/{r['no']}",
            f"Return {r['no']} to {supplier} is a draft: {r['reason']}", "Store",
            "Give the challan and the vehicle and dispatch it", _day(r["created_at"]), act="grn.create",
            see=("grn.create", "po.create"),
        )  # fmt: skip


def _services(db: Session, today: date) -> Iterator[Stuck]:
    for r in services.open_lines(db):
        if r["need_by"] is None or r["need_by"] >= today:
            continue
        people = frozenset(str(c) for c in (r["requester"], r["on_behalf_of"]) if c)
        names = " or ".join(name_of(db, c) for c in sorted(people)) or "the requester"
        yield Stuck(
            "service", r["po_no"], f"#/purchase-orders/{r['po_no']}",
            f"Service from {r['supplier']} ({r['description']}, line {r['line_no']}) was due by "
            f"{r['need_by']:%d %b %Y} and is not confirmed",
            f"Requester: {names}", "Confirm how much of the service was done (Confirm services)", r["need_by"],
            amount=(Decimal(r["left"]) * Decimal(r["unit_price"])).quantize(Decimal("0.01")),
            people=people, see=("po.create",),
        )  # fmt: skip


def _approvals(db: Session) -> Iterator[Stuck]:
    for r in _rows(
        db,
        "select r.no, r.total_value, s.approver, s.delegate, s.opened_at, s.reminded_at, s.task_id, "
        "(select coalesce(i.name, l.free_text) from request_line l left join item i on i.code = l.item_code "
        "where l.request_no = r.no and l.status <> 'cancelled' order by l.line_no limit 1) as item "
        "from approval_step s "
        "join request r on r.no = s.request_no where s.status = 'pending' and s.round = r.approval_round "
        "and r.status = 'submitted' and s.reminded_at is not null",
    ):
        who = str(r["delegate"] or r["approver"])
        yield Stuck(
            "approval", r["no"], f"#/requisitions/{r['no']}",
            f"Waiting for approval; reminded on {_day(r['reminded_at']):%d %b %Y} and still not decided",
            f"Approver: {name_of(db, who)}", "Approve, reject or return the request", _day(r["opened_at"]),
            amount=Decimal(r["total_value"]), people=frozenset({who}), see=("request.approve",),
            task_id=r["task_id"], issue="Waiting for the Manager to approve", short_title=r["item"],
        )  # fmt: skip


def _proposals(db: Session) -> Iterator[Stuck]:
    holders: dict[str, str] = {}
    for p in _rows(
        db,
        "select * from proposal where status = 'pending' or (status = 'approved' and execution = 'failed') order by id",
    ):
        failed = p["status"] == "approved"
        if p["action"] in OWN_ROWS and not failed:
            continue
        need = p["required_permission"]
        if need not in holders:
            roles = [r[0] for r in db.execute(text("select role from role_permission where action = :a order by role"), {"a": need})]  # fmt: skip
            holders[need] = " or ".join(roles) or f"someone allowed {need}"
        payload = p["payload"] or {}
        summary = p["summary"]
        if p["action"] == budget_periods.ADJUST:
            summary = budget_periods.adjustment_words(db, summary, payload)
        subject = proposal_subject(p["action"], payload)
        next_step = "Approve or reject it on Approvals"
        if failed:  # approved, but its action failed: someone allowed to approve it runs it again
            error = str((p["result"] or {}).get("error") or "unknown error")
            summary = f"Approved, but it did not go through ({error}): {summary}"
            next_step = (  # a payment run is decided only on its own page, with a one-time code
                "Fix the cause, then propose the payment run again"
                if p["action"] == "payment_run.approve"
                else "Fix the cause, then retry it"
            )
        yield Stuck(
            "proposal", f"Proposal {p['id']}", f"#/decisions?proposal={p['id']}", summary, holders[need],
            next_step, _day(p["decided_at"] if failed else p["created_at"]),
            amount=None if p["value"] is None else Decimal(p["value"]), act=need, see=(need,),
            not_by=frozenset({str(p["proposed_by_id"])}) if p["proposed_by_type"] == "user" else frozenset(),
            subject=subject, record_no=subject or summary,
        )  # fmt: skip


def proposal_subject(action: str, payload: dict[str, Any]) -> str | None:
    keys = {
        "rfq.send": ("rfq_no", "rfq"),
        "rfq.award_short": ("rfq_no", "rfq"),
        "rfq.award_approve": ("rfq_no", "rfq"),
        "invoice.release_block": ("invoice",),
        "payment_run.approve": ("run_no",),
        "po.accept_variance": ("po_no", "po"),
    }
    return next(
        (
            str(payload[key])
            for key in keys.get(
                action, ("po_no", "invoice_no", "request_no", "receipt", "contract", "supplier", "item")
            )
            if payload.get(key)
        ),
        None,
    )


def _orders(db: Session) -> Iterator[Stuck]:
    """Orders every approver of which made them (C1): only a change to the approval rules lets them go on."""
    for r in _rows(db, "select no, total, hold_reason, created_at from po where status = 'draft' and hold_reason like :h", h=f"{NO_APPROVER}%"):  # fmt: skip
        yield Stuck(
            "order", r["no"], f"#/purchase-orders/{r['no']}", str(r["hold_reason"]), "Admin (the approval rules)",
            "Name an approver who did not make the order, then submit it again", _day(r["created_at"]),
            amount=Decimal(r["total"]), act="admin.rules", see=("admin.rules", "po.create"),
        )  # fmt: skip


def waiting_consolidated(db: Session) -> list[dict[str, Any]]:
    """The sources of a consolidated order that wait for the order itself: still to approve, still to submit, or held.

    One row per `po_line_source` (a consolidated line serves several request lines, WP10), so the same source is never
    reported twice. The order is the thing to act on; the request line is what waits for it."""
    return _rows(
        db,
        "select s.po_no, s.po_line_no, s.request_no, s.request_line_no, s.qty, s.need_by, l.unit_price, "
        "p.status, p.hold_reason, p.buyer, p.created_at, "
        "(select a.approver from po_approval_step a where a.po_no = p.no and a.status = 'pending' "
        "and a.round = p.approval_round order by a.step limit 1) as approver "
        "from po_line_source s join po p on p.no = s.po_no "
        "join po_line l on l.po_no = s.po_no and l.line_no = s.po_line_no "
        "where p.consolidation_proposal_id is not null and s.status in ('open', 'part_received') "
        "and (p.status in ('draft', 'submitted') or p.hold_reason is not null) "
        "order by p.no, s.po_line_no, s.need_by nulls last, s.request_no, s.request_line_no",
    )


def _consolidated(db: Session) -> Iterator[Stuck]:
    """A consolidated order's sources while the order waits: blocked by a hold, or waiting for approval or submission.
    One row per source; the order is whose person acts."""
    for r in waiting_consolidated(db):
        held = r["hold_reason"] is not None
        submitted = r["status"] == "submitted"
        code = str(r["approver"] if submitted and r["approver"] else r["buyer"] or "")
        owner = name_of(db, code) if code else "Buyer"
        need = f", needed by {r['need_by']:%d %b %Y}" if r["need_by"] else ""
        reason = (
            f"{r['request_no']} line {r['request_line_no']} ({r['qty']}{need}) waits for consolidated order "
            f"{r['po_no']}, which "
            + (f"is held: {r['hold_reason']}" if held else "waits for approval" if submitted else "is still a draft")
        )
        yield Stuck(
            "consolidated_source", f"{r['request_no']}/{r['request_line_no']}",
            f"#/purchase-orders/{r['po_no']}", reason, f"Buyer: {owner}" if not submitted else f"Approver: {owner}",
            "Clear the hold and submit the order again, or cancel it" if held
            else "Approve the order, then send it: the source gets its goods once it is sent" if submitted
            else "Submit the order for approval",
            _day(r["created_at"]), amount=(Decimal(r["qty"]) * Decimal(r["unit_price"])).quantize(Decimal("0.01")),
            act="po.approve" if submitted else "po.create", people=frozenset({code}) if code else frozenset(),
            see=("po.create", "po.approve"),
        )  # fmt: skip


def _suppliers(db: Session, today: date, calendar: BusinessCalendar) -> Iterator[Stuck]:
    ctx = alerts.Context(db, today, calendar)
    for rule, (act, step) in BUYER_ALERTS.items():
        for f in alerts.RULES[rule](ctx):
            yield Stuck(
                "supplier", f.subject_id, f.link, f"{f.title}. {f.detail}", "Buyer", step, f.since or today,
                act=act, see=(act,), party="supplier" if f.rule == "late_delivery" else "internal",
                action_label="Send reminder", short_title=f.title,
            )  # fmt: skip


def _demand(db: Session) -> Iterator[Stuck]:
    """Cases a change in the ERP's demand left: the buyer revises an order, the store returns what was issued too many."""
    for c in demand_cases.open_cases(db):
        kind = c["owner_kind"]
        code = org_code_of(db, int(c["assignee"]))
        act = demand_cases.ACTS[kind]
        yield Stuck(
            "demand", c["doc_no"], demand_cases.link(c["doc_type"], c["doc_no"]), str(c["title"]),
            f"{'Buyer' if kind == 'buyer' else 'Store'}: {name_of(db, code)}", str((c["payload"] or {}).get("next_step", "")),
            demand_cases.since(c["created_at"]), amount=None if c["amount"] is None else Decimal(c["amount"]),
            act=act, people=frozenset({code}) if code else frozenset(), see=(act,),
            case={
                "task_id": c["task_id"], "owner_kind": kind, "outcomes": list(demand_cases.OUTCOMES[kind]),
                "note_needed": list(demand_cases.NOTE_NEEDED), "priority": c["priority"],
            },
            task_id=c["task_id"],
        )  # fmt: skip


def _late_supply(db: Session) -> Iterator[Stuck]:
    """Orders that bring what a material request needs after it needs it (rule Q17): the buyer expedites or buys
    elsewhere."""
    for c in supply_cases.listing(db, status="open"):
        code = org_code_of(db, int(c["assignee"]))
        yield Stuck(
            "late_supply", c["po_no"], f"#/purchase-orders/{c['po_no']}", str(c["title"]), f"Buyer: {name_of(db, code)}",
            str((c["payload"] or {}).get("next_step", "")), demand_cases.since(c["created_at"]),
            amount=supply_cases.amount(db, c), act=supply_cases.ACTS, people=frozenset({code}) if code else frozenset(),
            see=(supply_cases.ACTS, "stock.view"),
            case={
                "task_id": c["task_id"], "owner_kind": "buyer", "outcomes": list(supply_cases.OUTCOMES),
                "note_needed": list(supply_cases.NOTE_NEEDED), "close_url": f"/api/supply-risks/{c['task_id']}/close",
            },
            task_id=c["task_id"],
        )  # fmt: skip


EMAIL_ACT = {"po": "po.send", "rfq": "rfq.create", "invoice": "invoice.match"}


def _email_failed(db: Session) -> Iterator[Stuck]:
    """A mail the outbox gave up on. Gone once a later mail for the same document has gone out (block 11, 5.3)."""
    rows = _rows(
        db,
        "select id, title, assignee, payload, created_at, case_key from task where kind = 'email_failed' "
        "and status in ('open', 'overdue') order by id",
    )
    for r in rows:
        p = r["payload"] or {}
        linked, ref = str(p.get("linked_type") or ""), p.get("ref")
        if (
            linked
            and ref
            and db.execute(
                text(
                    "select 1 from email_message where direction = 'out' and linked_type = :t and linked_id = :r "
                    "and status = 'sent' and sent_at > :at and (not :dispatch or job_kind = 'po_dispatch') limit 1"
                ),
                {
                    "t": linked,
                    "r": str(ref),
                    "at": r["created_at"],
                    "dispatch": str(r["case_key"] or "").startswith("po-dispatch:"),
                },
            ).first()
        ):
            continue  # a newer mail for the document got through: the sweep resolves the case
        act = EMAIL_ACT.get(linked, "admin.settings")
        code = org_code_of(db, int(r["assignee"]))
        link = {
            "invoice": f"#/invoices/{ref}",
            "po": f"#/purchase-orders/{ref}",
            "rfq": f"#/rfqs/{ref}",
        }.get(linked, "#/exceptions")
        yield Stuck(
            "email_failed", str(ref or r["id"]), link, str(r["title"]),
            name_of(db, code) if code else "Not assigned",
            "Check the address in supplier records and send the document again from its page",
            _day(r["created_at"]), act=act, see=(act, "admin.settings"), task_id=r["id"],
            case_key=r["case_key"] or f"email:{r['id']}",
        )  # fmt: skip


def _held_stock(db: Session) -> Iterator[Stuck]:
    """Each open hold a person must decide (5.3). A receipt's quarantine waiting for inspection is its inspection row,
    goods above an order are their `receipt_excess` row, and a hold on a draft return is its `return_draft` row."""
    rows = _rows(
        db,
        "select h.id, h.item_code, h.location_code, h.quality, h.left_qty, h.held_at, h.gr_no, h.reason, "
        "(h.quality = 'blocked' and h.source = 'decision' and parent.source = 'receipt') as rejected, "
        "coalesce(i.name, h.item_code) as item, i.base_uom, coalesce(l.name, h.location_code) as place "
        "from stock_hold h left join stock_hold parent on parent.id = h.parent_id "
        "left join item i on i.code = h.item_code left join location l on l.code = h.location_code "
        "where h.closed_at is null and h.left_qty > 0 and h.source <> 'excess' and not (h.source = 'receipt' and exists ("
        "select 1 from goods_receipt g where g.no = h.gr_no and g.inspection_status = 'pending')) "
        "and not exists (select 1 from supplier_return_line rl join supplier_return r on r.no = rl.return_no "
        "where rl.hold_id = h.id and r.status = 'draft') order by h.id",
    )
    for r in rows:
        hold_link = f"#/returns?view=holds&hold={r['id']}"
        next_step = (
            "Decide the hold: release to usable or block"
            if r["quality"] == "quarantine"
            else "Return it to the supplier or scrap it"
        )
        quantity = " ".join(filter(None, (format_qty(r["left_qty"]), unit_words(r.get("base_uom")))))
        yield Stuck(
            "held_stock", f"HOLD-{r['id']}", "#/inventory",
            f"{quantity} of {r['item']} held at {r['place']}", "Store",
            next_step, _day(r["held_at"]), act="stock.quality", see=("stock.view", "stock.quality"),
            case_key=f"held_stock:{r['id']}",
            party="supplier" if r["rejected"] else "internal", short_title=r["item"],
            record_no=r["gr_no"] if r["rejected"] else None,
            record_link=f"#/receiving/{quote(r['gr_no'], safe='')}" if r["rejected"] else hold_link,
            action_label="Raise return" if r["rejected"] else None,
            action_link=hold_link if r["rejected"] else None,
            issue=f"{quantity} of {r['item']} rejected at inspection: {r['reason']}" if r["rejected"] else None,
        )  # fmt: skip


def _job_failure_words(kind: str, error: str, attempts: int) -> tuple[str, str, str]:
    if kind == "replenishment":
        if error.startswith("TypeError: conversion from NoneType to Decimal"):
            return (
                "Daily restock",
                "The daily restock run stopped because an item has a missing quantity.",
                "Check item quantities in the reorder settings, then run again.",
            )
        return "Daily restock", "The daily restock run stopped.", "Check the restock settings, then run again."
    title = job_name(kind) if kind not in {"", "None"} else "Background job"
    return (
        title,
        f"The background job stopped after {attempts} attempts.",
        "Review the job and run it again once the cause is fixed.",
    )


def _job_failed(db: Session) -> Iterator[Stuck]:
    """A background job that failed its last attempt: a case for the first administrator (5.4)."""
    rows = _rows(
        db,
        "select id, title, assignee, payload, created_at from task where kind = 'job_failed' "
        "and status in ('open', 'overdue') order by id",
    )
    from p2p.platform import tenants  # noqa: PLC0415 - the job lives in the control database

    for r in rows:
        p = r["payload"] or {}
        job_id = p.get("job_id")
        status = None
        if job_id is not None:
            with tenants.control_engine().connect() as c:
                status = c.execute(text("select status from job where id = :i"), {"i": int(job_id)}).scalar()
            if status == "done":
                continue  # the sweep resolves the case now the job has run
        code = org_code_of(db, int(r["assignee"]))
        attempts = int(p.get("attempts") or 0)
        title, reason, next_step = _job_failure_words(str(p.get("kind")), str(p.get("last_error") or ""), attempts)
        yield Stuck(
            "job_failed", f"JOB-{job_id or r['id']}", f"#/audit-jobs/failed-jobs?taskId={r['id']}",
            reason,
            name_of(db, code) if code else "Administrator",
            next_step,
            _day(r["created_at"]), act="admin.settings", see=("admin.settings",), task_id=r["id"],
            case_key=f"job:{job_id or r['id']}", title=title,
            case={"job": {"title": title, "attempts": attempts, "status": status or "failed"}},
        )  # fmt: skip


NEXT_BY_KIND = {  # what the person does with work an AI capability handed over (11a.5)
    "intake_email": "Read the email and raise the request by hand",
    "read_supplier_reply": "Read the supplier's reply and enter the quote on the RFQ",
    "supplier_message": "Read the supplier's email and act on the order",
    "read_invoice_email": "Read the invoice email and enter the invoice by hand",
}


AI_ACTS = {  # who does a switched-off capability's work by hand: the permission of its owners
    "intake": "rfq.create",
    "planning": "stock.view",
    "sourcing": "rfq.create",
    "execution": "po.create",
    "invoice_ap": "invoice.match",
}


def _ai_handover(db: Session) -> Iterator[Stuck]:
    """Work a switched-off AI capability gave to a person: an email to read, a workflow or a recommendation to finish."""
    rows = _rows(
        db,
        "select id, title, assignee, payload, created_at from task where kind = 'ai_handover' "
        "and status in ('open', 'overdue') order by id",
    )
    for r in rows:
        p, code = r["payload"] or {}, org_code_of(db, int(r["assignee"]))
        yield Stuck(
            "ai_handover", str(p.get("ref") or r["id"]), str(p.get("link") or "#/exceptions"), str(r["title"]),
            name_of(db, code) if code else "Not assigned",
            NEXT_BY_KIND.get(str(p.get("kind")), "Finish the work by hand, then close the task"), _day(r["created_at"]),
            act=AI_ACTS.get(str(p.get("capability"))), people=frozenset({code}) if code else frozenset(),
            see=("admin.settings", *((AI_ACTS[str(p.get("capability"))],) if str(p.get("capability")) in AI_ACTS else ())),
            task_id=r["id"],
        )  # fmt: skip


STOP_RECORDS = {"po": "purchase-orders", "request": "requisitions", "rfq": "rfqs"}  # subject type: its page
ADD_BUDGET = (
    "Add the missing budget (Adjust a budget on Close; a second Finance person approves it), then retry the stop",
    "Add budget",
    "#/close?adjust=true",
)


def _stop_fix(code: str | None) -> tuple[str | None, str | None, str | None]:
    """The owner's next step, its button and where it goes, for the reasons that have one."""
    return ADD_BUDGET if code == "no_budget" else (None, None, None)


def _need_reviews(db: Session) -> Iterator[Stuck]:
    """A typed request the need check or the Autopilot holds (it may repeat an open one): the requester's manager
    allows it or declines it, with a reason."""
    for r in demand_list.person_reviews(db):
        who = int(r["assignee"])
        code = org_code_of(db, who)
        repeats, more = r["repeats"][:3], len(r["repeats"]) - 3
        said = f"May repeat {', '.join(repeats)}" + (f" and {more} more" if more > 0 else "") if repeats else ""
        others = (
            need_check_note.template([f for f in r["flags"] if f != "duplicate"])
            if set(r["flags"]) - {"duplicate"}
            else ""
        )
        yield Stuck(
            "autopilot_stop", str(r["source_ref"]), "#/exceptions", ". ".join(filter(None, [said, others])) or "Needs a person",
            f"Manager: {name_of(db, code)}" if code else "Manager", "Allow the request or decline it",
            _day(r["created_at"]), act="request.approve", people=frozenset({code}) if code else frozenset(),
            see=("request.approve",), task_id=r["task_id"], case_key=str(r["case_key"] or ""), check=partial(_is, who),
            case={"need_id": r["id"], "revision": r["source_revision"]}, title="Request to check",
            record_no=str(r["source_ref"]), action_label="Decide",
        )  # fmt: skip


def _is(owner: int, user_id: int) -> bool:
    return user_id == owner


def _autopilot_stops(db: Session) -> Iterator[Stuck]:
    """Each open stop the Autopilot handed to a named person (`autopilot_stop`): the task is the case and keeps its own
    owner, step and due time (`agents/autopilot.py`), so the sweep leaves it alone. Only its assignee acts (retries it);
    the people who run the stopped step see it read only, with who owns it."""
    from p2p.agents import autopilot  # noqa: PLC0415 - the agents' rules read the platform
    from p2p.orders import autopilot_release  # noqa: F401, PLC0415 - registers the retry of an order
    from p2p.sourcing import autopilot_buying  # noqa: F401, PLC0415 - registers the retry of a route and an RFQ

    rows = _rows(
        db,
        "select t.id, t.title, t.assignee, t.payload, t.created_at, t.case_key, l.id as log_id, l.reason_code "
        "from task t left join lateral (select id, reason_code from autopilot_log where task_id = t.id "
        "and decision = 'stop' order by id desc limit 1) l on true "
        "where t.kind = 'autopilot_stop' and t.status in ('open', 'overdue') order by t.id",
    )
    reviews = {r["task_id"] for r in demand_list.person_reviews(db)}  # decided as a request to check
    for r in rows:
        if r["id"] in reviews:
            continue
        p, who = r["payload"] or {}, int(r["assignee"])
        code, subject = org_code_of(db, who), p.get("subject") or {}
        action, ref = str(p.get("action") or ""), str(subject.get("ref") or r["id"])
        page = STOP_RECORDS.get(str(subject.get("type")))
        record = f"#/{page}/{quote(ref, safe='')}" if page else None
        number = _demand_document(db, ref) if subject.get("type") == "autopilot_demand_line" else None
        fix, label, fix_link = _stop_fix(r["reason_code"])
        review = "request.approve" if action == "request.create" else autopilot.ACTION_OWNERS.get(action, "po.create")
        act = str(p.get("permission") or review)
        role = str(p.get("owner_role") or "owner").replace("_", " ").capitalize()
        retry = r["log_id"] is not None and action in autopilot.RETRY_HANDLERS and not p.get("setup_exception")
        yield Stuck(
            "autopilot_stop", ref, "#/exceptions", str(p.get("reason") or r["title"]),
            f"{role}: {name_of(db, code)}" if code else role,
            fix or str((p.get("next_action") or {}).get("label") or "Review the Autopilot stop"),
            _day(r["created_at"]), act=act, people=frozenset({code}) if code else frozenset(),
            see=(act, review), task_id=r["id"], case_key=str(r["case_key"] or ""),
            check=partial(_is, who),
            case={"retry_log_id": r["log_id"]} if retry else None,
            record_link=record, action_label=label, action_link=fix_link, record_no=number,
        )  # fmt: skip


def _demand_document(db: Session, line_id: str) -> str | None:
    """The ERP or request document a demand line came from (its own id is only the platform's)."""
    return db.execute(
        text("select source_ref from autopilot_demand_line where id::text = :i"), {"i": line_id}
    ).scalar_one_or_none()


def _sourcing_cases(
    db: Session, nexts: dict[str, tuple[str, str]] = SOURCING_NEXT, *, owner_prefix: str = ""
) -> Iterator[Stuck]:
    """The sourcing cases of block 6 (an RFQ closed short, a reply not read, a quote expired before its order, a
    contract line held for path A or B) and the order cases of block 8 (an order not acknowledged after the reminders,
    an acknowledgement by email to record, an order email not read). Each is an open task of its buyer."""
    rows = _rows(
        db,
        "select id, kind, title, assignee, payload, created_at from task where kind = any(:k) "
        "and status in ('open', 'overdue') order by id",
        k=list(nexts),
    )
    for r in rows:
        p, code = r["payload"] or {}, org_code_of(db, int(r["assignee"]))
        act, step = nexts[str(r["kind"])]
        ref = str(
            p.get("ref")
            or p.get("rfq_no")
            or p.get("po_no")
            or (f"{p.get('request_no')}/{p.get('line_no')}" if p.get("request_no") else r["id"])
        )
        owner = name_of(db, code) if code else "Not assigned"
        yield Stuck(
            str(r["kind"]), ref, str(p.get("link") or "#/exceptions"), str(r["title"]),
            f"{owner_prefix}: {owner}" if owner_prefix else owner, step, _day(r["created_at"]), act=act,
            people=frozenset({code}) if code else frozenset(), see=(act,), task_id=r["id"],
        )  # fmt: skip


def _invoice_tasks(db: Session, now: datetime) -> Iterator[Stuck]:
    """The bills of block 10 waiting for a person: an authorisation or an approval past its 18 working hours, and an
    invoice mail whose sender failed authentication (that one at once)."""
    rows = _rows(
        db,
        "select id, kind, title, assignee, payload, due_at, created_at from task "
        "where kind = any(:k) and status in ('open', 'overdue') order by id",
        k=["invoice_authorise", "invoice_approve", "invoice_sender_check"],
    )
    for r in rows:
        kind = str(r["kind"])
        if kind in ("invoice_authorise", "invoice_approve") and r["due_at"] > now:
            continue
        p = r["payload"] or {}
        code = org_code_of(db, int(r["assignee"]))
        person = (
            name_of(db, code)
            if code
            else db.execute(
                text("select display_name from user_profile where user_id = :u"), {"u": int(r["assignee"])}
            ).scalar()
            or "a person"
        )
        no = str(p.get("invoice_no") or "")
        if kind == "invoice_sender_check":
            yield Stuck(
                kind,
                str(p.get("email_id") or r["id"]),
                "#/invoices",
                f"Invoice mail from {p.get('from') or 'an unknown address'} was not read: {r['title']}",
                f"AP: {person}",
                "Read the email and enter the bill by hand, or ask the supplier to send from its registered address",
                _day(r["created_at"]),
                see=("invoice.view", "invoice.book", "invoice.match"),
                people=frozenset({code}) if code else frozenset(),
            )
            continue
        inv = db.execute(
            text(
                "select i.supplier_invoice_no, coalesce(s.trade_name, s.legal_name), i.total, i.authoriser "
                "from invoice i join supplier s on s.code = i.supplier_code where i.no = :n"
            ),
            {"n": no},
        ).first()
        if inv is None:
            continue
        people = {code} if code else set()
        deputy = p.get("deputy")
        if deputy:
            people.add(str(deputy))
        next_step = "Authorise or reject the bill" if kind == "invoice_authorise" else "Approve or reject the bill"
        yield Stuck(
            kind,
            no,
            f"#/invoices/{no}",
            f"Bill {inv[0]} from {inv[1]} for {format_inr(inv[2])} waits for you",
            f"Named person: {name_of(db, code) if code else 'not assigned'}",
            next_step,
            _day(r["due_at"]),
            amount=Decimal(inv[2]),
            people=frozenset(people),
            see=("invoice.view", "invoice.match", "invoice.approve"),
        )


def _payments(db: Session, today: date, calendar: BusinessCalendar) -> Iterator[Stuck]:
    """The payment work stuck with a person: a returned payment to pay again, items left out of a run, tax at source
    waiting for the tax owner, a recorded payment the bank has not settled, and an advance paid but not used."""
    see = ("payment.approve", "payment.record", "tds.confirm")
    for r in _rows(
        db,
        "select t.id, t.kind, t.title, t.assignee, t.payload, t.created_at, p.run_no, p.fail_reason, assignee.display_name as owner_name, "
        "coalesce(s.trade_name, s.legal_name) as supplier_name from task t "
        "left join user_profile assignee on assignee.user_id = t.assignee "
        "left join payment p on p.no = t.payload->>'payment' "
        "left join supplier s on s.code = p.supplier_code "
        "where t.kind = any(:k) and t.status in ('open', 'overdue') order by t.id",
        k=["payment_failed", "payment_left_out"],
    ):
        code = org_code_of(db, int(r["assignee"]))
        kind = "payment_failed" if r["kind"] == "payment_failed" else "payment_left_out"
        payload = r["payload"] or {}
        run_no = payload.get("run") or r["run_no"]
        reason = bank_return_reason(str(payload.get("reason") or r.get("fail_reason") or ""))
        payment_no = payload.get("payment")
        href = f"#/payments/runs/{quote(run_no, safe='')}" if run_no else "#/payments/runs"
        if payment_no:
            href += "?" + urlencode({"payment": payment_no})
        supplier = str(payload.get("supplier") or "")
        bank_details = (
            kind == "payment_failed"
            and supplier
            and any(word in reason.lower() for word in ("ifsc", "account number", "bank details"))
        )
        yield Stuck(
            kind,
            str(payment_no or run_no or r["id"]),
            href,
            f"Payment to {r['supplier_name']} failed"
            if kind == "payment_failed" and r["supplier_name"]
            else str(r["title"]),
            r.get("owner_name") or "Unassigned",
            "Record the new payment, or plan the next run"
            if kind == "payment_failed"
            else "Name another approver or a deputy",
            _day(r["created_at"]),
            act="payment.record" if kind == "payment_failed" else "payment.approve",
            people=frozenset({code}) if code else frozenset(),
            see=see,
            short_title=r["supplier_name"],
            record_link=href if run_no else None,
            action_label="Fix bank details" if bank_details else None,
            action_link=f"#/vendors/{quote(supplier, safe='')}" if bank_details else None,
            issue=f"Payment returned by the bank: {reason}" if kind == "payment_failed" and reason else None,
        )
    for r in _rows(
        db,
        "select t.id, t.invoice_no, t.section_code, t.amount, t.booked_on, i.supplier_code "
        "from tds_entry t join invoice i on i.no = t.invoice_no where t.status = 'proposed' "
        "and t.booked_on <= :d order by t.booked_on, t.id",
        d=today,
    ):
        if working_days_between(_day(r["booked_on"]), today, calendar) <= 2:
            continue
        yield Stuck(
            "tds_to_confirm",
            r["invoice_no"],
            f"#/invoices/{r['invoice_no']}",
            f"Tax at source {r['section_code']} of {format_inr(Decimal(r['amount']))} on {r['invoice_no']} "
            "has waited more than 2 working days",
            "Tax owner",
            "Confirm the section and the amount, or change the section with a reason",
            _day(r["booked_on"]),
            amount=Decimal(r["amount"]),
            act="tds.confirm",
            see=("tds.confirm", "payment.view"),
        )
    for r in _rows(
        db,
        "select p.no, p.run_no, p.recorded_at, p.amount, p.supplier_code, "
        "coalesce(s.trade_name, s.legal_name) as supplier "
        "from payment p join supplier s on s.code = p.supplier_code where p.status = 'recorded' "
        "and p.recorded_at <= :d order by p.recorded_at",
        d=today,
    ):
        if working_days_between(_day(r["recorded_at"]), today, calendar) <= 3:
            continue
        yield Stuck(
            "payment_unsettled",
            r["no"],
            "#/payments",
            f"Payment {r['no']} to {r['supplier']} was recorded and the bank has not settled it after 3 working days",
            "Finance",
            "Import the bank statement or mark it failed",
            _day(r["recorded_at"]),
            amount=Decimal(r["amount"]),
            act="payment.record",
            see=("payment.record", "payment.view"),
            short_title=r["supplier"],
            record_link=f"#/payments/runs/{quote(r['run_no'], safe='')}" if r["run_no"] else None,
        )
    for r in _rows(
        db,
        "select r.id, r.po_no, r.status, a.gross - a.used_gross as unused, po.status as po_status from advance_request r "
        "join advance a on a.request_id = r.id join po on po.no = r.po_no "
        "where r.status in ('paid', 'recovering') and a.gross > a.used_gross order by r.id",
    ):
        if r["po_status"] != "cancelled" and r["status"] != "recovering":
            continue
        yield Stuck(
            "advance_unused",
            r["po_no"],
            f"#/purchase-orders/{r['po_no']}",
            f"An advance of {format_inr(Decimal(r['unused']))} was paid on {r['po_no']} and is not used",
            "Finance",
            "Raise a debit note to recover what was not used",
            today,
            amount=Decimal(r["unused"]),
            act="advance.request",
            see=("advance.request", "payment.view"),
        )


def _reconciliation(db: Session, today: date) -> Iterator[Stuck]:
    """Reconciliation work nobody has finished: bank lines no payment is matched to, differences left on a supplier's
    statement, and small suppliers' invoices at or near the MSMED Act deadline. Read from the tables and services the
    Reconciliation tabs use; nothing is written."""
    books, banker = ("invoice.view", "payment.view"), ("payment.view", "payment.propose")
    for r in _rows(
        db,
        "select id, value_date, narration, utr, amount, why, imported_at, direction from bank_statement_line "
        "where status = 'open' order by value_date nulls last, id limit 200",
    ):
        what = f"{'Debit' if r['direction'] == 'debit' else 'Credit'} of {format_inr(Decimal(r['amount']))}"
        said = str(r["narration"] or r["utr"] or "").strip()
        yield Stuck(
            "bank_line", str(r["id"]), "#/reconciliation/bank",
            f"{what} on the bank statement" + (f" ({said})" if said else "") + (f": {r['why']}" if r["why"] else " is not matched to a payment"),
            "Finance", "Match it to a payment, or say it is a bank charge or not ours",
            _day(r["value_date"] or r["imported_at"]), amount=Decimal(r["amount"]), act="payment.propose", see=banker,
            short_title=said or None,
        )  # fmt: skip
    for r in _rows(
        db,
        "select v.id, v.imported_at, coalesce(s.trade_name, s.legal_name) as supplier, "
        "count(*) filter (where l.resolved_by is null) as open_lines, count(*) as lines from vendor_statement v "
        "join supplier s on s.code = v.supplier_code join vendor_statement_line l on l.statement_id = v.id "
        "where l.outcome not in ('matched', 'balance') and l.row_no is not null group by v.id, s.trade_name, s.legal_name "
        "having count(*) filter (where l.resolved_by is null) > 0 order by v.imported_at, v.id",
    ):
        yield Stuck(
            "statement_difference", str(r["id"]), "#/reconciliation/supplier-statements",
            f"{r['supplier']}'s statement differs from our books on {count(int(r['open_lines']), 'line')} "
            f"({int(r['lines']) - int(r['open_lines'])} explained)",
            "AP", "Explain each difference with a note, or ask the supplier for the missing document",
            _day(r["imported_at"]), act="invoice.book", see=books, short_title=r["supplier"],
        )  # fmt: skip
    warn = int(settings.number(db, "msme_warn_days", "7"))
    for r in reconciliation.msme_due(db, today, warn):
        late = r["days_late"] > 0
        yield Stuck(
            "msme_deadline", str(r["invoice"]), "#/reconciliation/msme",
            f"{r['supplier']} ({str(r['msme_category']).replace('_', ' ')}): invoice {r['number']} of {format_inr(Decimal(r['total']))} "
            + (f"is {count(int(r['days_late']), 'day')} past its payment deadline" if late else f"is due by the deadline of {r['deadline']:%d %b %Y}"),
            "Finance", "Pay it in the next run, or plan one before the deadline",
            min(r["deadline"], today), amount=Decimal(r["total"]), act="payment.propose", see=books,
            short_title=r["supplier"], record_no=r["number"],
        )  # fmt: skip


def _monitoring(db: Session, today: date, calendar: BusinessCalendar) -> Iterator[Stuck]:
    """The monitoring capability's items (WP11): a check nobody confirmed, a shelf lower than the books, a draft nobody
    submitted. The rule is in `agents/monitoring.py`; the sweep gives each row its one case, deadline and escalation."""
    from p2p.agents import monitoring  # noqa: PLC0415 - the agents' rules read the platform

    for i in monitoring.items(db, today, calendar):
        yield Stuck(
            i.kind, i.ref, i.link, i.reason, i.owner, i.next_step, i.since,
            act=i.act, see=i.see, people=i.people, not_by=i.not_by,
        )  # fmt: skip


def _planning_signals(db: Session) -> Iterator[Stuck]:
    """The plan signals already raised (WP11): each is one open `planning_signal` task of the planner, and the task is the
    case (its due time and its escalation are the task's own)."""
    from p2p.agents import triggers  # noqa: PLC0415 - the triggers read the plan

    for r in triggers.open_signals(db):
        p = r["payload"] or {}
        code = org_code_of(db, int(r["assignee"]))
        act = str(p.get("act") or "mrp.run")
        since = p.get("since")
        late_order = p.get("order") if p.get("signal") == "po_late" else None
        below_level = p.get("signal") == "below_level"
        title = None
        if below_level:
            item, place = r["item_name"], r["location_name"]
            title = f"{item} at {place_words(place)}" if item and place else item or "Stock at its reorder point"
        yield Stuck(
            str(p.get("signal") or triggers.KIND), str(p.get("ref") or r["id"]), str(p.get("link") or "#/exceptions"),
            str((p.get("reason") if below_level else None) or r["title"]), f"Planner: {name_of(db, code)}" if code else "Planner",
            str(p.get("next_step") or ""), date.fromisoformat(str(since)) if since else _day(r["created_at"]),
            act=act, see=(act, "stock.view", "material.manage"),
            people=frozenset({code}) if code else frozenset(), task_id=int(r["id"]),
            case_key=str(r["case_key"] or ""), title=title,
            record_link=f"#/purchase-orders/{quote(late_order, safe='')}" if late_order else None,
        )  # fmt: skip


def collect(db: Session, today: date, calendar: BusinessCalendar) -> list[Stuck]:
    """Every stuck case in the company, whoever must act."""
    return [
        *_invoices(db),
        *_receipts(db),
        *_invoice_tasks(db, business_now()),
        *_unordered(db),
        *_services(db, today),
        *_approvals(db),
        *_proposals(db),
        *_suppliers(db, today, calendar),
        *_orders(db),
        *_consolidated(db),
        *_demand(db),
        *_late_supply(db),
        *_ai_handover(db),
        *_autopilot_stops(db),
        *_need_reviews(db),
        *_email_failed(db),
        *_held_stock(db),
        *_job_failed(db),
        *_sourcing_cases(db),
        *_sourcing_cases(db, ORDER_NEXT),
        *_sourcing_cases(db, RECEIPT_NEXT, owner_prefix="Buyer"),
        *_sourcing_cases(db, shortage_cases.NEXT, owner_prefix="Buyer"),
        *_payments(db, today, calendar),
        *_reconciliation(db, today),
        *_monitoring(db, today, calendar),
        *_planning_signals(db),
    ]


# ---- what one person sees ---------------------------------------------------------------------


def _may_act(s: Stuck, user_id: int, me: str | None, granted: set[str]) -> bool:
    return action_refusal(s, user_id, me, granted) is None


def action_refusal(s: Stuck, user_id: int, me: str | None, granted: set[str]) -> str | None:
    if s.refusal is None and me is not None and me in s.people:
        return None
    if granted & set(s.hidden_from):
        return "this is not their work"
    if s.act is None:
        return "only a person assigned to this step may act"
    if s.act not in granted:
        return f"needs `{s.act}`"
    if s.refusal is not None:
        refusal = s.refusal(user_id)
        if refusal is not None:
            return refusal
    if str(user_id) in s.not_by:
        return "segregation of duties requires a different person"
    if s.check is not None and not s.check(user_id):
        return "this person does not meet the requirements for this step"
    return None


def _case_fields(db: Session, s: Stuck) -> dict[str, Any] | None:
    """The one open case of a row (block 11): its task, who has it, when it is due, whether it is late, its level."""
    key = s.case_key or f"{s.kind}:{s.ref}"
    row = None
    if s.task_id is not None:
        row = db.execute(
            text(
                "select id, assignee, due_at, status, escalation_level from task "
                "where id = :i and status in ('open', 'overdue')"
            ),
            {"i": s.task_id},
        ).first()
    if row is None:
        row = db.execute(
            text(
                "select id, assignee, due_at, status, escalation_level from task "
                "where case_key = :k and status in ('open', 'overdue') order by id limit 1"
            ),
            {"k": key},
        ).first()
    if row is None:
        return None
    code = org_code_of(db, int(row[1]))
    due = row[2]
    person = (
        db.execute(text("select name, designation from org_user where code = :c"), {"c": code}).first()
        if code
        else None
    )
    label = str(person[0]) if person else None
    if label is None:  # a login with no person record still has an owner: its own display name
        found = db.execute(text("select display_name from user_profile where user_id = :u"), {"u": int(row[1])}).first()
        label = str(found[0]) if found and found[0] else None
    return {
        "task_id": row[0],
        "assignee": code or label or f"user:{row[1]}",
        "assignee_name": label or f"login {row[1]}",
        "assignee_role": person[1] if person else None,
        "due_at": due.isoformat() if hasattr(due, "isoformat") else str(due),
        "overdue": row[3] == "overdue" or due < business_now(),
        "level": row[4],
    }


def _owner_display(db: Session, s: Stuck, fields: dict[str, Any]) -> tuple[str | None, str | None]:
    name = fields.get("assignee_name")
    owner_role, separator, _ = s.owner.partition(": ")
    role = fields.get("assignee_role") or (owner_role if separator else None)
    if s.kind == "approval" or role == "Approver":
        role = "Manager"
    if name and not name.startswith("login "):
        return name, role
    if s.waiting_for and separator and s.kind == "invoice":
        return s.waiting_for, role
    if s.people:
        people = _rows(
            db, "select name, designation from org_user where code = any(:codes) order by name", codes=sorted(s.people)
        )
        if people:
            return " or ".join(p["name"] for p in people), role or (
                people[0]["designation"] if len(people) == 1 else None
            )
    return None, role or (owner_role if not fields else None)


def present(db: Session, s: Stuck, acts: bool, today: date, calendar: BusinessCalendar) -> dict[str, Any]:
    """One stuck case as the screens show it: its reason, owner, next step, age in working days and its case."""
    fields = _case_fields(db, s)
    case = dict(s.case) if s.case else {}
    if fields:
        case.update(fields)
    owner_name, owner_role = _owner_display(db, s, fields or {})
    return (
        {
            "kind": s.kind, "kind_title": KINDS[s.kind], "ref": s.ref, "link": s.link, "reason": s.reason,
            "owner": s.owner,
            "area": AREA_BY_KIND[s.kind], "party": s.party or PARTY_BY_KIND.get(s.kind, "internal"),
            "action_label": s.action_label or CASE_ACTIONS.get(s.kind, "Review case"),
            "owner_name": owner_name, "owner_role": owner_role,
            **({"record_no": s.record_no} if s.record_no else {}),
            **({"record_link": s.record_link} if s.record_link else {}),
            **({"action_link": s.action_link} if s.action_link else {}),
            **({"short_title": s.short_title} if s.short_title else {}),
            **({"issue": s.issue} if s.issue else {}),
            "next_step": f"Waiting for {s.waiting_for}" if s.waiting_for and not acts else s.next_step,
            "since": s.since.isoformat(),
            "age_days": working_days_between(s.since, today, calendar),
            "amount": None if s.amount is None else str(s.amount), "mine": acts, "case": case or None,
            **({"tone": "neutral"} if s.calm else {}),
            "task_id": (fields or {}).get("task_id") or s.task_id,
            **({"title": s.title} if s.title else {}),
            **({"subject": s.subject} if s.subject else {}),
        }
    )  # fmt: skip


def for_user(
    db: Session,
    user_id: int,
    today: date,
    calendar: BusinessCalendar,
    *,
    kind: str | None = None,
    mine: bool = False,
) -> list[dict[str, Any]]:
    """The rows this login may see (one kind, or only those they must act on, when asked), oldest first."""
    granted = set(permissions.granted(db, user_id))
    me = org_code_of(db, user_id)
    out: list[dict[str, Any]] = []
    overview = "audit.view" in granted  # the administrator sees every row, read only, as on the control tower
    for s in collect(db, today, calendar):
        if kind and s.kind != kind:
            continue
        if not (overview or (me is not None and me in s.people) or granted & set(s.see)):
            continue
        if granted & set(s.hidden_from) and not overview:
            continue
        acts = _may_act(s, user_id, me, granted)
        if mine and not acts:
            continue
        out.append(present(db, s, acts, today, calendar))
    out.sort(key=lambda r: (-r["age_days"], r["since"], r["kind"], r["ref"]))
    return out


def with_cases(db: Session, today: date, calendar: BusinessCalendar) -> list[tuple[dict[str, Any], Stuck]]:
    """Every stuck case in the company, each as shown and as found (who acts, the people named), oldest first."""
    out = [(present(db, s, False, today, calendar), s) for s in collect(db, today, calendar)]
    out.sort(key=lambda pair: (-pair[0]["age_days"], pair[0]["since"], pair[0]["kind"], pair[0]["ref"]))
    return out


def everything(db: Session, today: date, calendar: BusinessCalendar) -> list[dict[str, Any]]:
    """Every stuck case in the company, read only, oldest first (the Purchase Manager's view of the team's work)."""
    return [row for row, _ in with_cases(db, today, calendar)]
