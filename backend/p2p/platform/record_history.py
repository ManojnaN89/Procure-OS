"""The History tab of every record that has one: goods receipt, payment run, material request, service entry, return to
supplier, supplier bank change, stock check and purchase request.

One line for each thing that happened, oldest first, as date and time, who, and what in a sentence. A step the system
took says "Automated action" (the screen draws the Autopilot star). Everything is read from where it was recorded: the
audit log for decisions and the document's own tables for what was posted, paid or confirmed. A line is never made up: a
step with no record is not in the timeline.
"""

from decimal import Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.formulas.money import format_inr, format_qty
from p2p.platform.timeline import _day, _event, _names, _Who

Event = dict[str, Any]


def _audit(db: Session, entity: str, refs: str | list[str], actions: tuple[str, ...]) -> list[dict[str, Any]]:
    """Audit rows for one reference (or several) of one entity, oldest first."""
    wanted = [refs] if isinstance(refs, str) else list(refs)
    if not wanted:
        return []
    return [
        dict(r)
        for r in db.execute(
            text(
                "select at, action, entity_id, actor_type, actor_id, before, after, reason from audit_event "
                "where entity = :e and entity_id = any(:r) and action = any(:a) order by at, id"
            ),
            {"e": entity, "r": wanted, "a": list(actions)},
        ).mappings()
    ]


def _items(values: Any) -> str:
    """A mapping of names to quantities as one phrase: {"RM-01": "10"} reads "RM-01 10"."""
    if not isinstance(values, dict):
        return ""
    return ", ".join(f"{name} {format_qty(qty)}" for name, qty in values.items())


def _reason(row: dict[str, Any]) -> str:
    return f": {row['reason']}" if row["reason"] else ""


def _oldest(events: list[Event]) -> list[Event]:
    return sorted(events, key=lambda e: e["at"] or "")


# ---- goods receipt -------------------------------------------------------------------------------------------------

GRN_ACTIONS = (
    "grn.post", "grn.inspect", "grn.inspect_by_receiver", "grn.gate_return", "grn.reverse", "cutover.receipt",
)  # fmt: skip


def _grn_items(db: Session, gr_no: str) -> str:
    rows = db.execute(
        text(
            "select coalesce(l.description, 'line ' || x.po_line_no::text) as name, coalesce(l.uom, '') as uom, "
            "x.qty_received, x.qty_rejected from gr_line x "
            "left join po_line l on l.po_no = x.po_no and l.line_no = x.po_line_no "
            "where x.gr_no = :n order by x.po_line_no"
        ),
        {"n": gr_no},
    ).mappings()
    parts = []
    for row in rows:
        rejected = f", {format_qty(row['qty_rejected'])} rejected" if row["qty_rejected"] else ""
        parts.append(f"{row['name']} {format_qty(row['qty_received'])} {row['uom']}".rstrip() + rejected)
    return _names(parts)


def _grn_line(who: _Who, db: Session, gr_no: str, row: dict[str, Any], po_no: str) -> Event | None:
    action, after = row["action"], row["after"] or {}
    actor = who.actor(row["actor_type"], row["actor_id"])
    if action == "grn.post":
        what = f"Received {_grn_items(db, gr_no) or 'the goods'} against {after.get('po') or po_no}"
        if after.get("pending_inspection"):
            what += " · waiting for inspection"
        return _event(row["at"], actor, what)
    if action == "grn.inspect":
        accepted = sum((Decimal(str(v)) for v in (after.get("accepted") or {}).values()), Decimal(0))
        rejected = Decimal(str(after.get("rejected") or 0))
        what = f"Inspected the delivery · {format_qty(accepted)} accepted"
        if rejected:
            what += f", {format_qty(rejected)} rejected"
        return _event(row["at"], actor, what)
    if action == "grn.inspect_by_receiver":
        return _event(row["at"], actor, "Inspected the delivery (the person who received it may inspect it here)")
    if action == "grn.gate_return":
        return _event(row["at"], actor, f"Returned the goods at the gate · return {after.get('return')}")
    if action == "grn.reverse":
        return _event(row["at"], actor, f"Reversed the receipt{_reason(row)}")
    if action == "cutover.receipt":
        return _event(row["at"], actor, "Loaded from the old system")
    return None


def goods_receipt_timeline(db: Session, gr_no: str) -> list[Event]:
    """Received, inspected, returned at the gate, reversed."""
    gr = db.execute(text("select * from goods_receipt where no = :n"), {"n": gr_no}).mappings().first()
    if gr is None:
        return []
    who = _Who(db)
    events = [
        e
        for row in _audit(db, "goods_receipt", gr_no, GRN_ACTIONS)
        if (e := _grn_line(who, db, gr_no, row, str(gr["po_no"])))
    ]
    if not events:
        events.append(_event(gr["created_at"], who.person(gr["received_by"]), f"Received against {gr['po_no']}"))
    return _oldest(events)


# ---- payment run ---------------------------------------------------------------------------------------------------

PAYMENT_RUN_ACTIONS = (
    "payment_run.propose", "payment_run.submit_review", "payment_run.step_approved", "payment_run.approve",
    "payment_run.reject", "payment_run.cancel", "payment_run.file", "payment_run.item_removed",
)  # fmt: skip
PAYMENT_ACTIONS = ("payment.record", "payment.settle", "payment.fail", "payment.reverse", "payment.single_signer")


def _payment_run_line(who: _Who, row: dict[str, Any]) -> Event | None:
    action, after = row["action"], row["after"] or {}
    total = f" · {format_inr(after['total'])}" if after.get("total") is not None else ""
    what: str | None = {
        "payment_run.propose": f"Prepared the payment run{total}",
        "payment_run.submit_review": "Sent the run for review",
        "payment_run.step_approved": f"Approved step {after.get('step', '')}"
        + (f" ({after['role']})" if after.get("role") else ""),
        "payment_run.approve": "Approved the payment run",
        "payment_run.reject": "Rejected the payment run",
        "payment_run.file": "Made the bank file",
        "payment_run.item_removed": f"Left out {after.get('item')}"
        + (f": {after['reason']}" if after.get("reason") else ""),
    }.get(action)
    if action == "payment_run.cancel":
        why = row["reason"] or after.get("cancel_reason")
        what = "Cancelled the payment run" + (f": {why}" if why else "")
    if what is None:
        return None
    if action in {"payment_run.approve", "payment_run.step_approved"} and row["reason"]:
        what += f": {row['reason']}"
    return _event(row["at"], who.actor(row["actor_type"], row["actor_id"]), what)


def _payment_line(who: _Who, row: dict[str, Any], payments: dict[str, dict[str, Any]]) -> Event | None:
    pay = payments.get(str(row["entity_id"]), {})
    supplier = who.suppliers.get(str(pay.get("supplier_code")), str(pay.get("supplier_code") or "the supplier"))
    amount = f" of {format_inr(pay['amount'])}" if pay.get("amount") is not None else ""
    no = row["entity_id"]
    action = row["action"]
    what: str | None = {
        "payment.record": f"Recorded payment {no}{amount} to {supplier}",
        "payment.settle": f"Payment {no} settled from the bank statement",
        "payment.fail": f"Payment {no} came back from the bank{_reason(row)}",
        "payment.reverse": f"Payment {no} reversed{_reason(row)}",
        "payment.single_signer": f"Payment {no} signed by one person (single signer)",
    }.get(action)
    return _event(row["at"], who.actor(row["actor_type"], row["actor_id"]), what) if what else None


def payment_run_timeline(db: Session, run_no: str) -> list[Event]:
    """Proposed, reviewed, each approval step, the file, left-out items; and what happened to its payments."""
    run = db.execute(text("select * from payment_run where no = :n"), {"n": run_no}).mappings().first()
    if run is None:
        return []
    who = _Who(db)
    payments = {
        str(r["no"]): dict(r)
        for r in db.execute(
            text("select no, supplier_code, amount from payment where run_no = :n"), {"n": run_no}
        ).mappings()
    }
    events = [e for row in _audit(db, "payment_run", run_no, PAYMENT_RUN_ACTIONS) if (e := _payment_run_line(who, row))]
    events += [
        e for row in _audit(db, "payment", list(payments), PAYMENT_ACTIONS) if (e := _payment_line(who, row, payments))
    ]
    if not events:
        events.append(_event(run["created_at"], who.person(run["proposed_by"]), "Prepared the payment run"))
    return _oldest(events)


# ---- material request ----------------------------------------------------------------------------------------------

MATERIAL_REQUEST_ACTIONS = (
    "material_request.create", "material_request.add_lines", "material_request.check",
    "material_request.release", "material_request.issue", "material_request.cancel",
    "material_request.change", "material_request.reserve", "reservation.post",
    "stock_check.propose", "stock_check.confirm",
)  # fmt: skip


def _material_request_line(row: dict[str, Any]) -> str | None:
    action, after = row["action"], row["after"] or {}
    if action in {"material_request.create", "material_request.add_lines"}:
        lines = [str(part) for part in after.get("lines") or []]
        head = (
            f"Created the material request for {after['order']}"
            if action == "material_request.create" and after.get("order")
            else "Created the material request"
            if action == "material_request.create"
            else "Added lines"
        )
        return head + (f" · {_names(lines)}" if lines else "")
    if action == "material_request.check":
        parts = [
            f"{label} {_items(after.get(key))}"
            for key, label in (("reserved_now", "set aside"), ("short", "short"))
            if after.get(key)
        ]
        what = "Checked against stock" + (f" · {' · '.join(parts)}" if parts else "")
        if after.get("purchase_request"):
            what += f" · purchase request {after['purchase_request']} made"
        return what
    if action == "material_request.release":
        return f"Released stock · {_items(after.get('released'))}{_reason(row)}"
    if action == "material_request.issue":
        return f"Issued {_items(after.get('issued'))}"
    if action == "material_request.cancel":
        return f"Cancelled the material request{_reason(row)}"
    if action == "material_request.change":
        return f"Demand changed{_reason(row)}"
    if action == "material_request.reserve":
        return f"Set stock aside for safety stock · {_items(after.get('reserved_now'))}{_reason(row)}"
    if action == "reservation.post":
        return f"Told the ERP to set aside {_items(after.get('advised'))}"
    if action == "stock_check.propose":
        return f"Store check {after.get('check')} sent to Stores"
    if action == "stock_check.confirm":
        made = after.get("requests") or after.get("created_requests") or []
        return f"Store check {after.get('check')} confirmed" + (
            f" · created {_names([str(n) for n in made])}" if made else ""
        )
    return None


def material_request_timeline(db: Session, mr_no: str) -> list[Event]:
    """Made, changed by demand, checked, set aside, issued, cancelled; its store checks and purchase requests."""
    head = db.execute(text("select * from material_request where no = :n"), {"n": mr_no}).mappings().first()
    if head is None:
        return []
    who = _Who(db)
    events = [
        _event(row["at"], who.actor(row["actor_type"], row["actor_id"]), what)
        for row in _audit(db, "material_request", mr_no, MATERIAL_REQUEST_ACTIONS)
        if (what := _material_request_line(row))
    ]
    for r in db.execute(
        text(
            "select distinct r.no, r.created_at, r.requester from material_request_buy b "
            "join material_request_line l on l.id = b.mr_line_id join request r on r.no = b.request_no "
            "where l.mr_no = :n order by r.created_at, r.no"
        ),
        {"n": mr_no},
    ).mappings():
        events.append(_event(r["created_at"], who.person(r["requester"]), f"Purchase request {r['no']} made"))
    if not events:
        events.append(_event(head["created_at"], who.person(head["created_by"]), "Created the material request"))
    return _oldest(events)


# ---- service entry -------------------------------------------------------------------------------------------------

SERVICE_ACTIONS = ("service.confirm", "service.reverse", "cutover.service_entry")


def service_entry_timeline(db: Session, no: str) -> list[Event]:
    """Confirmed (by app or emailed link) and reversed."""
    entry = db.execute(text("select * from service_entry where no = :n"), {"n": no}).mappings().first()
    if entry is None:
        return []
    who = _Who(db)
    events = []
    for row in _audit(db, "service_entry", no, SERVICE_ACTIONS):
        after, actor = row["after"] or {}, who.actor(row["actor_type"], row["actor_id"])
        if row["action"] == "service.confirm":
            what = (
                f"Confirmed {format_qty(after.get('qty'))} for {format_inr(after.get('amount'))} "
                f"on order {after.get('po')}"
            )
            if after.get("via") not in (None, "app"):
                what += " · through the emailed link"
        elif row["action"] == "service.reverse":
            what = f"Reversed the confirmation{_reason(row)}"
        else:
            what = "Loaded from the old system"
        events.append(_event(row["at"], actor, what))
    if not events:
        events.append(
            _event(
                entry["created_at"],
                who.person(entry["accepted_by"]),
                f"Confirmed {format_qty(entry['qty_accepted'])} for {format_inr(entry['amount_accepted'])} "
                f"on order {entry['po_no']}",
            )
        )
    return _oldest(events)


# ---- return to supplier --------------------------------------------------------------------------------------------

RETURN_ACTIONS = ("return.create", "return.dispatch", "return.outcome", "return.cancel", "return.mail")
OUTCOME_WORDS = {"replace": "replacement agreed", "no_replacement": "no replacement"}


def supplier_return_timeline(db: Session, no: str) -> list[Event]:
    """Created, dispatched, the buyer's outcome per line, claims raised, cancelled, the supplier told."""
    head = db.execute(text("select * from supplier_return where no = :n"), {"n": no}).mappings().first()
    if head is None:
        return []
    who = _Who(db)
    events = []
    for row in _audit(db, "supplier_return", no, RETURN_ACTIONS):
        after, actor = row["after"] or {}, who.actor(row["actor_type"], row["actor_id"])
        action = row["action"]
        if action == "return.create":
            supplier = who.suppliers.get(str(after.get("supplier")), str(after.get("supplier") or "the supplier"))
            what = f"Created the return to {supplier}"
            if after.get("lines"):
                what += f" · {after['lines']} lines"
            if after.get("receipt"):
                what += f" · from receipt {after['receipt']}"
            what += _reason(row)
        elif action == "return.dispatch":
            what = "Dispatched to the supplier"
            if after.get("gate"):
                what = "Returned the goods at the gate"
            if after.get("challan"):
                what += f" · challan {after['challan']}"
            if after.get("vehicle"):
                what += f" · vehicle {after['vehicle']}"
        elif action == "return.outcome":
            what = f"Line {after.get('line')}: {OUTCOME_WORDS.get(str(after.get('outcome')), after.get('outcome'))}"
        elif action == "return.cancel":
            what = f"Cancelled the return{_reason(row)}"
        else:
            what = "Emailed the supplier the return"
        events.append(_event(row["at"], actor, what))
    for claim in db.execute(
        text("select no, total, raised_at, raised_by from recovery_claim where return_no = :n order by raised_at, no"),
        {"n": no},
    ).mappings():
        events.append(
            _event(
                claim["raised_at"],
                who.person(claim["raised_by"]),
                f"Raised recovery claim {claim['no']} for {format_inr(claim['total'])}",
            )
        )
    if not events:
        events.append(_event(head["created_at"], who.person(head["created_by"]), "Created the return"))
    return _oldest(events)


# ---- supplier bank change ------------------------------------------------------------------------------------------

BANK_ACTIONS = ("supplier.bank_candidate", "supplier.bank_live", "supplier.bank_rejected")
CHANNEL_WORDS = {"staff": "entered by a buyer", "portal": "sent by the supplier"}


def supplier_bank_change_timeline(db: Session, candidate_id: int) -> list[Event]:
    """Requested, the call-back recorded, made live or rejected, superseded by a newer change."""
    candidate = (
        db.execute(text("select * from supplier_bank_candidate where id = :i"), {"i": candidate_id}).mappings().first()
    )
    if candidate is None:
        return []
    from p2p.suppliers.portal_details import redact  # noqa: PLC0415 - the supplier services import the platform

    account = str(candidate["account_no"])

    def why(row: dict[str, Any]) -> str:
        return f": {redact(row['reason'], account)}" if row["reason"] else ""

    who = _Who(db)
    events = []
    for row in _audit(db, "supplier", str(candidate["supplier_code"]), BANK_ACTIONS):
        after, actor = row["after"] or {}, who.actor(row["actor_type"], row["actor_id"])
        if str(after.get("candidate")) != str(candidate_id):
            continue
        action = row["action"]
        if action == "supplier.bank_candidate":
            what = f"New bank account {after.get('account')} requested · {CHANNEL_WORDS.get(str(after.get('channel')), '')}".rstrip()
            what += why(row)
            if after.get("superseded"):
                what += " · replaced the earlier pending change"
        elif action == "supplier.bank_live":
            what = f"Made the account live · {after.get('account')}"
            if after.get("method"):
                what += f" · checked by {after['method']}"
        else:
            what = f"Rejected the bank change{why(row)}"
        events.append(_event(row["at"], actor, what))
    for row in _audit(db, "supplier_bank_candidate", str(candidate_id), ("supplier.bank_callback",)):
        spoke_to = (row["after"] or {}).get("spoke_to")
        events.append(
            _event(
                row["at"],
                who.actor(row["actor_type"], row["actor_id"]),
                f"Called the number on file and spoke to {redact(str(spoke_to), account)}",
            )
        )
    if candidate["status"] == "superseded" and candidate["decided_at"]:
        events.append(_event(candidate["decided_at"], ("Automated action", True), "Superseded by a newer bank change"))
    return _oldest(events)


# ---- stock check ---------------------------------------------------------------------------------------------------

STOCK_CHECK_ACTIONS = ("stock_check.reject", "stock_check.send_back", "stock_check.resend", "stock_check.supersede")
STOCK_MR_ACTIONS = ("stock_check.propose", "stock_check.confirm", "stock_check.correct")
TRIGGER_WORDS = {
    "job": "the morning run",
    "schedule": "the scheduled run",
    "event": "a stock change",
    "change": "changed demand",
    "import": "the ERP import",
}


def _stock_check_line(row: dict[str, Any], check_no: str) -> str | None:
    action, after = row["action"], row["after"] or {}
    if action == "stock_check.propose":
        if str(after.get("check")) != check_no:
            return None
        what = f"Sent to Stores for confirmation · {after.get('lines', '')} lines".rstrip()
        if after.get("short"):
            what += f" · short {_items(after['short'])}"
        return what
    if action == "stock_check.confirm":
        if str(after.get("check")) != check_no:
            return None
        what = "Confirmed the stock check"
        if after.get("set_aside"):
            what += f" · set aside {_items(after['set_aside'])}"
        made = after.get("requests") or after.get("created_requests") or []
        if made:
            what += f" · created {_names([str(n) for n in made])}"
        return what
    if action == "stock_check.correct":
        return f"Corrected the stock · usable {row['before'].get('usable')} to {after.get('usable')}{_reason(row)}"
    if action == "stock_check.reject":
        return f"Rejected the stock check{_reason(row)}"
    if action == "stock_check.send_back":
        return f"Sent the stock check back to Planning{_reason(row)}"
    if action == "stock_check.resend":
        return f"Sent the stock check back to Stores{_reason(row)}" + (
            f" · replacement {after['replacement']}" if after.get("replacement") else ""
        )
    if action == "stock_check.supersede":
        return f"Replaced by {after.get('replacement')} (the figures moved)"
    return None


def stock_check_timeline(db: Session, no: str) -> list[Event]:
    """Proposed, confirmed, corrected, rejected, sent back, replaced."""
    head = db.execute(text("select * from stock_check where no = :n"), {"n": no}).mappings().first()
    if head is None:
        return []
    who = _Who(db)
    events = []
    for row in _audit(db, "stock_check", no, STOCK_CHECK_ACTIONS):
        what = _stock_check_line(row, no)
        if what:
            events.append(_event(row["at"], who.actor(row["actor_type"], row["actor_id"]), what))
    for row in _audit(db, "material_request", str(head["mr_no"]), STOCK_MR_ACTIONS):
        if row["action"] == "stock_check.correct" and not (
            row["at"] >= head["created_at"] and (head["confirmed_at"] is None or row["at"] <= head["confirmed_at"])
        ):
            continue
        what = _stock_check_line(row, no)
        if what:
            events.append(_event(row["at"], who.actor(row["actor_type"], row["actor_id"]), what))
    if not events:
        events.append(
            _event(
                head["created_at"],
                ("Automated action", True),
                f"Store check created by {TRIGGER_WORDS.get(str(head['trigger']), head['trigger'])}",
            )
        )
    return _oldest(events)


# ---- purchase request ----------------------------------------------------------------------------------------------

REQUEST_ACTIONS = (
    "request.create", "request.submit", "request.approve", "request.approved", "request.auto_approve",
    "request.reject", "request.return", "request.withdraw", "request.cancel", "request.copy",
    "request.duplicate_override", "request.quantity_edit", "request.escalate", "request.remind",
    "request.deputy", "request.approver_no_login", "request.approval_stale", "request.combine",
    "request.line_reduce", "request.line_need_by",
)  # fmt: skip


def _request_line(row: dict[str, Any]) -> str | None:
    action, after, before = row["action"], row["after"] or {}, row["before"] or {}
    if action == "request.create":
        what = "Created the purchase request"
        if after.get("lines"):
            what += f" · {after['lines']} lines"
        if after.get("total_value") is not None:
            what += f" · {format_inr(after['total_value'])}"
        return what
    if action == "request.submit":
        rule = f" · {after['rule']} v{after['version']}" if after.get("rule") else ""
        return f"Submitted for approval{rule}"
    if action == "request.approve":
        what = f"Approved step {after.get('step', '')}".rstrip()
        if after.get("on_behalf_of"):
            what += f" for {after['on_behalf_of']}"
        return what + _reason(row)
    if action == "request.approved":
        return "Approved" + (f" · version {after['version']}" if after.get("version") else "")
    if action == "request.auto_approve":
        return "Approved automatically by the approval rule"
    if action == "request.reject":
        return f"Rejected{_reason(row)}"
    if action == "request.return":
        return f"Returned for changes{_reason(row)}"
    if action == "request.withdraw":
        return "Withdrew it (back to draft)"
    if action == "request.cancel":
        return f"Cancelled{_reason(row)}"
    if action == "request.copy":
        return f"Copied from {after.get('copied_from')}"
    if action == "request.duplicate_override":
        return f"Marked as not a duplicate{_reason(row)}"
    if action == "request.quantity_edit":
        return f"Changed the quantities{_reason(row)}"
    if action == "request.escalate":
        return f"Escalated to {after.get('may_also_decide') or 'the next approver'}"
    if action == "request.remind":
        return f"Reminded {after.get('approver')}"
    if action == "request.deputy":
        return f"Named {after.get('deputy')} as deputy for step {after.get('step')}"
    if action == "request.approver_no_login":
        return f"The approver {after.get('approver')} has no login"
    if action == "request.approval_stale":
        return f"Sent back: the request changed after this step was given it{_reason(row)}"
    if action in {"request.combine", "request.line_reduce"}:
        verb = "Combined" if action == "request.combine" else "Reduced"
        return f"{verb} line {after.get('line')}: {before.get('qty')} to {after.get('qty')}{_reason(row)}"
    if action == "request.line_need_by":
        return f"Line {after.get('line')} need-by moved to {_day(after.get('need_by'))}{_reason(row)}"
    return None


def request_timeline(db: Session, no: str) -> list[Event]:
    """Raised, submitted, each approval, returned, rejected, withdrawn, cancelled; the RFQ and orders made from it."""
    head = db.execute(text("select * from request where no = :n"), {"n": no}).mappings().first()
    if head is None:
        return []
    who = _Who(db)
    events = [
        _event(row["at"], who.actor(row["actor_type"], row["actor_id"]), what)
        for row in _audit(db, "request", no, REQUEST_ACTIONS)
        if (what := _request_line(row))
    ]
    for r in db.execute(
        text(
            "select distinct q.no, q.created_at, q.buyer from rfq q where q.request_no = :n "
            "or exists (select 1 from rfq_line l where l.rfq_no = q.no and l.request_no = :n) "
            "order by q.created_at, q.no"
        ),
        {"n": no},
    ).mappings():
        events.append(_event(r["created_at"], who.person(r["buyer"]), f"Made quotation request {r['no']}"))
    for r in db.execute(
        text(
            "select distinct p.no, p.created_at, p.buyer from po p where p.request_no = :n "
            "or exists (select 1 from po_request x where x.po_no = p.no and x.request_no = :n) "
            "or exists (select 1 from po_line l where l.po_no = p.no and l.request_no = :n) "
            "order by p.created_at, p.no"
        ),
        {"n": no},
    ).mappings():
        events.append(_event(r["created_at"], who.person(r["buyer"]), f"Made order {r['no']}"))
    if not events:
        events.append(_event(head["created_at"], who.person(head["requester"]), "Created the purchase request"))
    return _oldest(events)
