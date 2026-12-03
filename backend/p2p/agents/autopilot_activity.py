"""The Autopilot activity page: what Autopilot did by itself in a period, what it handed to a person, its checks.

Read only. Every row comes from `autopilot_log`; a step counts as done only when the business action happened (an
approval or award in the audit log, a sent phase for an RFQ or PO, the decision itself for a supplier change or a
reminder). Figures are worked out here, the page lays them out.
"""

from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any, Literal

from sqlalchemy.orm import Session

from p2p.agents import autopilot_visibility
from p2p.formulas.calendar import IST
from p2p.formulas.money import format_inr, round_money
from p2p.platform import permissions
from p2p.platform.rows import rows

Period = Literal["today", "week", "month"]
Group = Literal["done", "handed", "checks"]
CHECKS_SHOWN = 200

# What each finished step is called in the "Done by itself" list.
DONE_WORDS = {
    "request.approve": "Request approved",
    "rfq.send": "RFQ sent",
    "rfq.award": "Quotes awarded",
    "po.issue": "PO issued and sent",
    "po.send": "PO issued and sent",
    "supplier.change": "Supplier change accepted",
    "supplier.remind": "Supplier reminded",
    "delivery.remind": "Delivery reminder sent",
}
# Done when a sent phase follows the allowed decision.
SENT_ACTIONS = {"rfq.send", "po.issue", "po.send"}
# Done when the audit log shows Autopilot's approval or award.
AUDITED_ACTIONS = {"request.approve", "rfq.award"}
# Done with the allowed decision itself: the change or the reminder is applied in the same transaction.
IMMEDIATE_ACTIONS = {"supplier.change", "supplier.remind", "delivery.remind"}
STEP_WORDS = {
    "mrp.run": "Run MRP",
    "stock_check.confirm": "Confirm the stock check",
    "request.create": "Create a purchase request",
    "request.approve": "Approve the request",
    "source.route": "Choose the buying route",
    "rfq.send": "Send the RFQ",
    "quote.read": "Read a quote from email",
    "rfq.award": "Award the quotes",
    "po.draft": "Draft the PO",
    "po.issue": "Issue the PO",
    "po.send": "Send the PO",
    "supplier.change": "Accept the supplier's change",
    "supplier.remind": "Remind the supplier",
    "delivery.remind": "Chase the delivery",
    "receipt.reconcile": "Match the receipt",
}
# Why Autopilot stopped, in words, where the recorded reason is a check label or names a policy revision.
STOP_WORDS = {
    "stale_data": "ERP data is not fresh: load or sync it, then it goes on",
    "duplicate": "A similar open request may already cover this",
    "no_budget": "Not enough budget left",
    "supplier_ineligible": "The supplier needs the Buyer first (new, inactive or documents out of date)",
    "contract_no_room": "Not enough room left on the contract",
    "too_few_quotes": "Not enough qualifying quotes",
    "daily_cap": "Today's Autopilot limit for orders is used up",
    "unclear_rule": "No clear buying or approval rule applies",
    "kept_for_person": "The company keeps this step with a person",
    "autopilot_off": "Autopilot was switched off",
    "work_held": "Held until its owner retries it",
    "segregation_of_duties": "Needs another person (segregation of duties)",
    "unverified_reference": "The supplier's message could not be verified",
    "action_locked": "This step always needs a person",
}
RECORD_KINDS = {"request", "rfq", "po", "material_request", "stock_check", "goods_receipt", "invoice", "payment_run"}

_LOG = """
    select l.*, coalesce(t.assignee, l.assignee_id) as owner_id, owner.display_name as owner_name,
           t.status as task_status, t.created_at as task_since
    from autopilot_log l
    left join task t on t.id = l.task_id
    left join user_profile owner on owner.user_id = coalesce(t.assignee, l.assignee_id)
    where l.business_date between :start and :end
    order by l.occurred_at, l.id
"""
_AUDITED = """
    select entity, entity_id, action, after->>'policy_revision' as revision, after->'awards' as awards
    from audit_event
    where at >= :start and at < :end and (
        (entity = 'request' and action = 'request.approved' and actor_type = 'rule' and actor_id = 'autopilot.request')
        or (entity = 'rfq' and action = 'rfq.award' and actor_type = 'service' and actor_id = 'autopilot')
    )
    order by id
"""


def period_range(period: Period, today: date) -> tuple[date, date]:
    """Today; this week from Monday; this month from the 1st. Always up to today."""
    if period == "week":
        return today - timedelta(days=today.weekday()), today
    if period == "month":
        return today.replace(day=1), today
    return today, today


def _parent_id(row: dict[str, Any]) -> int | None:
    """A phase row's attempt key is `phase:<decision id>:<phase>`."""
    parts = str(row["attempt_key"]).split(":")
    return int(parts[1]) if len(parts) == 3 and parts[0] == "phase" and parts[1].isdigit() else None


def _subject_key(row: dict[str, Any]) -> tuple[str, str, str]:
    return row["action"], row["subject_type"], row["subject_ref"]


def group(log: list[dict[str, Any]], audited: set[tuple[str, str]]) -> dict[Group, list[dict[str, Any]]]:
    """Sort log rows (oldest first) into done, handed and checks. `audited` holds (action, ref) pairs the audit log
    shows Autopilot approved or awarded. A done row carries `done_at`; a PO issued and sent counts once."""
    decisions = {row["id"]: row for row in log if row["phase"] == "decision"}
    sent: dict[int, dict[str, Any]] = {}
    for row in log:
        parent = _parent_id(row)
        if row["phase"] == "sent" and parent is not None:
            sent.setdefault(parent, row)
    done: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for parent, phase in sent.items():
        decision = decisions.get(parent) or phase
        if decision["action"] not in SENT_ACTIONS:
            continue
        key = ("po" if decision["action"] in {"po.issue", "po.send"} else decision["action"], phase["subject_ref"])
        if key not in seen:
            seen.add(key)
            done.append({**decision, "done_at": phase["occurred_at"]})
    finished = set(sent)
    for row in decisions.values():
        if row["decision"] != "allow" or row["id"] in finished:
            continue
        action = row["action"]
        if action in IMMEDIATE_ACTIONS or (action in AUDITED_ACTIONS and (action, row["subject_ref"]) in audited):
            # each reminder or change is its own event; an approval or award counts once per round
            once = (
                action,
                f"{row['subject_ref']}:{row['subject_version'] if action in AUDITED_ACTIONS else row['id']}",
            )
            if once not in seen:
                seen.add(once)
                done.append({**row, "done_at": row["occurred_at"]})
            finished.add(row["id"])
    later_allow = {_subject_key(row): row["id"] for row in decisions.values() if row["decision"] == "allow"}
    handed: dict[tuple[str, str, str], dict[str, Any]] = {}
    checks: dict[tuple[str, str, str, str], dict[str, Any]] = {}
    for row in log:
        if row["decision"] == "stop" and row["phase"] in {"decision", "held"}:
            step = _subject_key(row)
            first = handed.get(step, {}).get("first_at", row["occurred_at"])
            handed[step] = {**row, "first_at": first, "resolved": later_allow.get(step, 0) > row["id"]}
        elif row["phase"] == "decision" and row["id"] not in finished:
            check_key = (*_subject_key(row), row["decision"])
            times = checks.get(check_key, {}).get("times", 0) + 1
            checks[check_key] = {**row, "times": times}
    return {
        "done": sorted(done, key=_newest, reverse=True),
        "handed": sorted(handed.values(), key=_newest, reverse=True),
        "checks": sorted(checks.values(), key=_newest, reverse=True),
    }


def _newest(item: dict[str, Any]) -> tuple[Any, int]:
    return item.get("done_at") or item["occurred_at"], item["id"]


def _check(row: dict[str, Any], code: str) -> dict[str, Any]:
    return next((item for item in row["checks"] or [] if item.get("code") == code), {})


def _record(row: dict[str, Any]) -> dict[str, Any] | None:
    kind, ref = row["subject_type"], row["subject_ref"]
    if kind == "po_delivery_group":
        kind, ref = "po", str(ref).rsplit(":", 2)[0]
    if kind not in RECORD_KINDS:
        return None
    return {"kind": kind, "ref": ref, "version": row["subject_version"] if kind == "po" else None}


def _limit_words(row: dict[str, Any], code: str) -> str:
    limit = _check(row, code).get("evidence", {}).get("limit")
    return f"within {format_inr(round_money(limit))}" if limit is not None else ""


def _done_reason(row: dict[str, Any]) -> str:
    action = row["action"]
    if action == "request.approve":
        within = _limit_words(row, "over_limit_request")
        return f"Budget checked, {within}" if within else "Budget and approval rule checked"
    if action in {"po.issue", "po.send"}:
        routes = _check(row, "unclear_rule").get("evidence", {}).get("buying_route")
        route = {str(r) for r in (routes if isinstance(routes, list) else [routes]) if r}
        how = (
            "Contract price"
            if "contract" in route
            else "Recommended quote"
            if route & {"quotation", "quote", "rfq"}
            else "Safe reorder"
            if route & {"reorder", "safe_reorder"}
            else "All checks passed"
        )
        within = _limit_words(row, "over_limit_po")
        return f"{how}, {within}" if within else how
    if action == "rfq.send":
        evidence = _check(row, "too_few_suppliers").get("evidence", {})
        if evidence.get("invited"):
            return f"{evidence['invited']} suppliers invited, as the buying rule needs"
        return "Sent by the buying rule"
    if action == "rfq.award":
        return "Recommended supplier, enough qualifying quotes"
    if action == "supplier.change":
        price = _check(row, "price_jump")
        if price.get("status") == "pass":
            return f"Price change within {price.get('evidence', {}).get('limit_pct')}%"
        return "Date or quantity change within the agreed tolerance"
    if action == "supplier.remind":
        return "No acknowledgement yet, by the follow-up rule"
    return "Delivery due, by the reminder rule"


def _stop_reason(row: dict[str, Any]) -> str:
    code = row["reason_code"]
    if code in {"over_limit_request", "over_limit_po"}:
        evidence = _check(row, code).get("evidence", {})
        if evidence.get("limit") is not None:
            return f"Above the Autopilot limit of {format_inr(round_money(evidence['limit']))}"
    if code == "price_jump":
        pct = _check(row, code).get("evidence", {}).get("limit_pct")
        if pct is not None:
            return f"Price is more than {pct}% above the last price paid"
    text = str(row["reason_text"] or "")
    if code in STOP_WORDS and (code != "supplier_ineligible" or text.endswith("needs review")):
        return STOP_WORDS[code]
    return text.replace(": needs review", " needs review") or "Autopilot stopped here"


def _check_result(row: dict[str, Any]) -> str:
    decision = row["decision"]
    if decision == "trial":
        return "Trial: would go ahead" if row["evidence"].get("would_outcome") == "allow" else "Trial: would stop"
    if decision == "external":
        return "The ERP does this step"
    if decision == "disabled":
        return "Retry no longer current" if row["reason_code"] == "retry_superseded" else "Step switched off"
    return "Checks passed"


def _details(row: dict[str, Any]) -> str:
    """The recorded reason and policy version, for the small line under a row ("checks passed" says nothing more)."""
    reason = "" if row["reason_code"] == "allowed" else str(row["reason_text"] or "")
    return " · ".join(part for part in (reason, f"Policy version {row['policy_revision']}") if part)


def _values(db: Session, done: list[dict[str, Any]], awards: dict[str, Any]) -> dict[int, Decimal | None]:
    """The value of each finished step, before GST: the recorded taxable value, else the order or the RFQ estimate."""
    records = [_record(row) for row in done]
    refs = [record["ref"] for record in records if record and record["kind"] == "po"]
    orders = {r["no"]: r["taxable"] for r in rows(db, "select no, taxable from po where no = any(:refs)", refs=refs)}
    values: dict[int, Decimal | None] = {}
    for row in done:
        action = row["action"]
        recorded = None
        if action in {"request.approve", "po.issue", "po.send"}:
            code = "over_limit_request" if action == "request.approve" else "over_limit_po"
            recorded = _check(row, code).get("evidence", {}).get("taxable")
        if recorded is None and action in {"rfq.send", "rfq.award"}:
            recorded = autopilot_visibility._done_value(
                db,
                {"recorded_value": None, "award_lines": awards.get(row["subject_ref"]), **row},
            )
        if recorded is None and action in {"po.issue", "po.send", "supplier.change"}:
            record = _record(row)
            recorded = orders.get(record["ref"]) if record else None
        values[row["id"]] = round_money(recorded) if recorded is not None else None
    return values


def _strip(db: Session, start: date, end: date, plant: str | None, autopilot_orders: int) -> dict[str, Any]:
    """Time and value for the period: orders placed, their value, how many Autopilot sent, request to order time."""
    orders = rows(
        db,
        """
        select p.no, p.taxable, p.created_at, r.created_at as requested_at
        from po p left join request r on r.no = p.request_no
        where p.status <> 'cancelled' and (p.created_at at time zone 'Asia/Kolkata')::date between :start and :end
          and (cast(:plant as text) is null or p.ship_to_location = :plant)
        """,
        start=start,
        end=end,
        plant=plant,
    )
    days = [
        (o["created_at"].astimezone(IST).date() - o["requested_at"].astimezone(IST).date()).days
        for o in orders
        if o["requested_at"] is not None and o["requested_at"] <= o["created_at"]
    ]
    average = (Decimal(sum(days)) / len(days)).quantize(Decimal("0.1")) if days else None
    return {
        "orders": len(orders),
        "orders_value": str(sum((round_money(o["taxable"]) for o in orders), Decimal("0.00"))),
        "by_autopilot": autopilot_orders,
        "request_to_order_days": None if average is None else str(average),
        "measured": len(days),
    }


def activity(db: Session, uid: int, now: datetime, period: Period, plant: str | None) -> dict[str, Any]:
    today = now.astimezone(IST).date()
    start, end = period_range(period, today)
    since = datetime.combine(start, datetime.min.time(), IST)
    until = datetime.combine(end + timedelta(days=1), datetime.min.time(), IST)
    admin = permissions.can(db, uid, "admin.settings")
    scope: dict[tuple[Any, ...], bool] = {}

    def visible(row: dict[str, Any]) -> bool:
        if plant and row["location_code"] != plant:
            return False
        if admin:
            return True
        key = (*_subject_key(row), row["location_code"], row["assignee_id"], row["evidence"].get("department"))
        if key not in scope:
            scope[key] = autopilot_visibility._in_scope(db, uid, row)
        return scope[key]

    log = [row for row in rows(db, _LOG, start=start, end=end) if visible(row)]
    parents = {pid for row in log if row["phase"] == "sent" and (pid := _parent_id(row)) is not None}
    known = {row["id"] for row in log}
    if missing := parents - known:  # a decision from before the period whose order went out in it
        log = [*rows(db, "select * from autopilot_log where id = any(:ids) order by id", ids=list(missing)), *log]
    audit_rows = rows(db, _AUDITED, start=since, end=until)
    audited = {("request.approve" if a["entity"] == "request" else "rfq.award", a["entity_id"]) for a in audit_rows}
    awards = {a["entity_id"]: a["awards"] for a in audit_rows if a["entity"] == "rfq" and a["awards"]}
    grouped = group(log, audited)
    values = _values(db, grouped["done"], awards)
    # A purchase moves through several steps (request, RFQ, PO): its value counts once, at its largest.
    by_case: dict[str, Decimal] = {}
    for row in grouped["done"]:
        value = values[row["id"]]
        if value is not None:
            by_case[row["case_key"]] = max(by_case.get(row["case_key"], Decimal("0.00")), value)
    done = [
        {
            "action": row["action"],
            "what": DONE_WORDS[row["action"]],
            "record": _record(row),
            "value": None if values[row["id"]] is None else str(values[row["id"]]),
            "reason": _done_reason(row),
            "at": row["done_at"],
            "details": f"Policy version {row['policy_revision']}",
        }
        for row in grouped["done"]
    ]
    handed = [
        {
            "action": row["action"],
            "what": STEP_WORDS.get(row["action"], row["action"]),
            "record": _record(row),
            "why": _stop_reason(row),
            "owner": row["owner_name"],
            "since": row["task_since"] or row["first_at"],
            "at": row["occurred_at"],
            "state": "closed"
            if row["resolved"] or (row["task_status"] and row["task_status"] not in {"open", "overdue"})
            else row["task_status"] or "open",
            "details": _details(row),
        }
        for row in grouped["handed"]
    ]
    checks = [
        {
            "action": row["action"],
            "what": STEP_WORDS.get(row["action"], row["action"]),
            "record": _record(row),
            "result": _check_result(row),
            "times": row["times"],
            "at": row["occurred_at"],
            "details": _details(row),
        }
        for row in grouped["checks"]
    ]
    orders_sent = sum(row["action"] in {"po.issue", "po.send"} for row in grouped["done"])
    return {
        "period": period,
        "from": start,
        "to": end,
        "summary": {
            "done": len(done),
            "done_value": str(sum(by_case.values(), Decimal("0.00"))),
            "handed": len(handed),
            "open": sum(item["state"] != "closed" for item in handed),
            "checks": len(checks),
        },
        "strip": _strip(db, start, end, plant, orders_sent),
        "done": done,
        "handed": handed,
        "checks": checks[:CHECKS_SHOWN],
    }
