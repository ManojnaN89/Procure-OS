"""The Autopilot activity page: what Autopilot did by itself in a period, what it handed to a person, its checks.

Read only. The table groups `autopilot_log` rows. A step counts as done when its business action happened.
The chains also show related milestones from the audit log.
"""

from collections.abc import Callable
from datetime import date, datetime, timedelta
from decimal import Decimal
from functools import cache
from typing import Any, Literal

from sqlalchemy.orm import Session

from p2p.agents import ai_feed, autonomy, autopilot_capacity, autopilot_policy, autopilot_visibility
from p2p.agents import autopilot_activity_chains as timeline
from p2p.formulas.calendar import IST
from p2p.formulas.money import format_inr, round_money
from p2p.invoices import service as invoices
from p2p.invoices import track
from p2p.platform import permissions
from p2p.platform.rows import rows

Period = Literal["today", "week", "month", "recent"]
Group = Literal["done", "handed", "checks"]
# Estimated manual handling time per completed dispatch, from the activity design.
RFQ_MINUTES = 15
ORDER_MINUTES = 20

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
ORDER_ACTIONS = {"po.issue", "po.send"}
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
    "supplier.remind": "Send reminder",
    "delivery.remind": "Send reminder",
    "receipt.reconcile": "Match the receipt",
    "invoice.read": "Review invoice",
    "invoice.match": "Review invoice match",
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
_COMPLETION_AUDITS = {
    "stock_check.confirm": "stock_check.confirm",
    "request.create": "request.create",
    "request.approve": "request.approved",
    "source.route": "sourcing.decide",
    "rfq.send": "rfq.send",
    "rfq.award": "rfq.award",
    "po.draft": "po.create",
    "po.issue": "po.send",
    "po.send": "po.send",
}
_DONE_STATIONS = {
    "po.issue": "Order sent",
    "po.send": "Order sent",
    "supplier.change": "Change accepted",
    "delivery.remind": "Delivery chased",
}
_WAIT_STATIONS = {
    "stock_check.confirm": "Confirm stock",
    "request.create": "Draft request",
    "request.approve": "Approve request",
    "source.route": "Choose route",
    "rfq.send": "Send RFQ",
    "quote.read": "Review quote",
    "rfq.award": "Award quotes",
    "po.draft": "Draft order",
    "po.issue": "Issue order",
    "po.send": "Send order",
    "supplier.change": "Review change",
}


def _completion(event: dict[str, Any]) -> str | None:
    if event["entity"] == "request" and event["action"] == "request.approved":
        if (event["actor_type"], event["actor_id"]) == ("rule", "autopilot.request"):
            return "request.approve"
    if event["entity"] == "rfq" and event["action"] == "rfq.award":
        if (event["actor_type"], event["actor_id"]) == ("service", "autopilot"):
            return "rfq.award"
    return None


def period_range(period: Period, today: date) -> tuple[date, date]:
    """Today; this week from Monday; this month from the 1st. Always up to today."""
    if period == "week":
        return today - timedelta(days=today.weekday()), today
    if period == "month":
        return today.replace(day=1), today
    if period == "recent":
        return today - timedelta(days=29), today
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


def _short_stop(row: dict[str, Any]) -> str:
    code = row["reason_code"]
    if code in {"over_limit_request", "over_limit_po"}:
        limit = _check(row, code).get("evidence", {}).get("limit")
        return (
            f"Above Autopilot limit {format_inr(round_money(limit))}" if limit is not None else "Above Autopilot limit"
        )
    return {
        "stale_data": "ERP data out of date",
        "duplicate": "Possible duplicate request",
        "no_budget": "Not enough budget",
        "supplier_ineligible": "Supplier needs review",
        "contract_no_room": "Contract limit reached",
        "too_few_quotes": "Too few qualifying quotes",
        "daily_cap": "Daily limit reached",
        "unclear_rule": "No clear rule",
        "kept_for_person": "Person required by policy",
        "autopilot_off": "Autopilot off",
        "work_held": "Waiting for retry",
        "segregation_of_duties": "Needs a different person",
        "unverified_reference": "Unverified supplier message",
        "action_locked": "Person always required",
        "price_jump": "Price above tolerance",
    }.get(code) or _stop_reason(row)


def _short_done(row: dict[str, Any]) -> str:
    if row["action"] == "request.approve":
        return _limit_words(row, "over_limit_request").capitalize() or "Within policy"
    if row["action"] in {"po.issue", "po.send"}:
        return _done_reason(row).split(", within ", 1)[0]
    if row["action"] == "rfq.send":
        invited = _check(row, "too_few_suppliers").get("evidence", {}).get("invited")
        if invited:
            return f"{invited} {'supplier' if invited == 1 else 'suppliers'} invited"
    return {
        "rfq.send": "Buying rule met",
        "rfq.award": "Enough qualifying quotes",
        "supplier.change": "Change within tolerance",
        "supplier.remind": "Awaiting acknowledgement",
        "delivery.remind": "Delivery due",
    }[row["action"]]


def _chains(
    db: Session,
    done: list[dict[str, Any]],
    handed: list[dict[str, Any]],
    events: list[dict[str, Any]],
    may_read: Callable[[timeline.Record], bool],
) -> tuple[list[dict[str, Any]], dict[timeline.Record, list[dict[str, Any]]]]:
    reasons = {
        (_COMPLETION_AUDITS.get(row["action"]), row["record"]["kind"], row["record"]["ref"]): _trail_reason(row)
        for row in reversed(done)
        if row["record"]
    }
    stations = []
    for event in events:
        station = timeline.audit_station(event)
        reason = reasons.get((event["action"], *station.key)) if event["actor_type"] != "user" else None
        if reason and event["action"] != "po.send":
            why = " · ".join(part for part in (station.reason, reason) if part)
            station = timeline.Station(station.label, station.record, station.at, station.state, why)
        stations.append(station)
    anchors = {
        timeline.audit_record(event)
        for event in events
        if event["action"] in {"request.approved", "mrp.release", "autopilot.po_undo"}
    }
    audited = {(event["action"], timeline.audit_record(event)) for event in events}
    for row in done:
        if record := row["record"]:
            station = timeline.Station(
                _DONE_STATIONS.get(row["action"], row["what"]), record, row["at"], reason=_trail_reason(row)
            )
            anchors.add(station.key)
            if (_COMPLETION_AUDITS.get(row["action"]), station.key) not in audited:
                stations.append(station)
    for row in handed:
        if record := row["record"]:
            station = timeline.Station(
                _WAIT_STATIONS.get(row["action"], row["what"]),
                record,
                row["at"],
                "person" if row["state"] == "closed" else "waiting",
                _trail_reason(row),
                short_reason=" · ".join(filter(None, [row["short_reason"], row["owner"]])),
                handoff=True,
            )
            anchors.add(station.key)
            stations.append(station)
    parents = timeline.links(db, {station.key for station in stations}, may_read)
    for event in events:
        if event["action"] == "mrp.release":
            for ref in (event["after"] or {}).get("material_requests", []):
                key = ("material_request", ref)
                if may_read(key):
                    parents.setdefault(key, set()).add(timeline.audit_record(event))
    return timeline.build(stations, parents, anchors), timeline.record_trails(stations, parents, anchors)


def _trail_reason(row: dict[str, Any]) -> str:
    return " · ".join(part for part in (row["details"], row.get("reason") or row.get("why"), row.get("owner")) if part)


def _passed(row: dict[str, Any]) -> list[str]:
    return [
        str(check["detail"]) for check in row["checks"] or [] if check.get("status") == "pass" and check.get("detail")
    ]


_DONE_DISPLAY = {
    "po.issue": "Issued and sent PO",
    "po.send": "Issued and sent PO",
    "rfq.send": "Sent RFQ",
    "request.approve": "Approved request",
}
_PERSON_DISPLAY = {
    "rfq.award": "Award",
    "request.approve": "Approve request",
    "po.issue": "Approve PO",
    "po.send": "Send PO",
    "rfq.send": "Send RFQ",
}


def _records(
    db: Session,
    done: list[dict[str, Any]],
    handed: list[dict[str, Any]],
    trails: dict[timeline.Record, list[dict[str, Any]]],
    today: date,
) -> list[dict[str, Any]]:
    activities: dict[timeline.Record, list[dict[str, Any]]] = {}
    for row in sorted([*done, *handed], key=lambda item: item["at"], reverse=True):
        if record := row["record"]:
            activities.setdefault((record["kind"], record["ref"]), []).append(row)
    facts = timeline.facts(db, set(activities))
    records = []
    for key, entries in activities.items():
        latest = entries[0]
        wait = next((entry for entry in entries if entry.get("state") in {"open", "overdue"}), None)
        fact = facts.get(key)
        status, tone, person, steps = (
            timeline.current(key[0], fact, today)
            if fact
            else ("Waiting" if wait else "Done", "waiting" if wait else "approved", None, [])
        )
        if wait and not person:
            person = _PERSON_DISPLAY.get(wait["action"], wait["what"])
        trail = trails.get(key, [])
        if fact and key[0] == "po":
            trail = _po_release_trail(trail, fact, entries)
        labels = {step["label"] for step in trail}
        records.append(
            {
                "record": latest["record"],
                "title": fact.get("title") if fact else None,
                "subtitle": timeline.subtitle(key[0], fact) if fact else None,
                "what": "Stopped for a person"
                if "state" in latest
                else _DONE_DISPLAY.get(latest["action"], latest["what"]),
                "value": next((entry["value"] for entry in entries if entry["value"] is not None), None)
                or timeline.record_amount(fact or {}),
                "at": latest["at"],
                "status": status,
                "tone": tone,
                "person_action": person,
                "owner": wait["owner"] if wait else None,
                "trail": trail + [step for step in steps if step["label"] not in labels],
                "checks_passed": list(dict.fromkeys(check for entry in reversed(entries) for check in entry["passed"])),
            }
        )
    return records


def _invoice_activity(
    db: Session, uid: int, since: datetime, until: datetime, plant: str | None
) -> list[dict[str, Any]]:
    """Use the audited automatic match. A match run by a person remains on the invoice."""
    matches = []
    for event in timeline.invoice_matches(db, since, until, plant):
        ref, after = event["ref"], event["after"] or {}
        if not invoices.can_read(db, uid, ref):
            continue
        blocked = after.get("result") == "blocked"
        price = "price_variance" in (after.get("reasons") or [after.get("reason")])
        what = (
            "Matched; stopped at price"
            if blocked and price
            else ("Matched; stopped for a person" if blocked else "Matched invoice")
        )
        why = "Price variance requires a decision" if blocked and price else event["reason"]
        matches.append(
            {
                "record": {"kind": "invoice", "ref": ref, "version": None},
                "action": "invoice.match",
                "what": what,
                "at": event["at"],
                "value": None,
                "details": event["rule_version"],
                "reason": why,
                "passed": [],
                "stopped": blocked,
            }
        )
    return matches


def _po_release_trail(
    trail: list[dict[str, Any]], fact: dict[str, Any], entries: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    sent = next(
        (
            row
            for row in entries
            if row["action"] in {"po.issue", "po.send"}
            and "state" not in row
            and str(row["record"]["version"]) == str(fact["version"])
        ),
        None,
    )
    if sent is None or fact["release_state"] != "sent":
        return trail
    issued, end = fact["drafted_at"], fact["available_at"]
    minutes = (end - issued) // timedelta(minutes=1)
    steps = [{"label": "PO issued", "progress": "done", "at": issued, "reason": _trail_reason(sent)}]
    if minutes > 0:
        steps.append(
            {
                "label": f"Undo window {minutes} min",
                "progress": "done",
                "at": issued,
                "end": end,
                "reason": "Nobody undid it",
            }
        )
    return sorted([*steps, *trail], key=lambda item: item["at"])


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


def _sent_orders(db: Session, since: datetime, until: datetime, plant: str | None) -> list[dict[str, Any]]:
    return rows(
        db,
        """
        select p.no, p.request_no, p.version, p.taxable, p.sent_at
        from po p
        left join po_approved_version av on av.po_no = p.no and av.version = p.approved_version
        where p.sent_at >= :since and p.sent_at < :until and p.status <> 'cancelled'
          and (p.touchless or av.approved_by = 'service:autopilot')
          and not exists (
              select 1 from po_approval_step st where st.po_no = p.no and st.round = p.approval_round
              and st.status = 'approved' and st.acted_by is not null and st.role <> ''
          )
          and (cast(:plant as text) is null or p.ship_to_location = :plant)
        order by p.sent_at, p.no
        """,
        since=since,
        until=until,
        plant=plant,
    )


def _undone_order_nos(db: Session, nos: set[str]) -> set[str]:
    """Which of these orders a person undid: what was done is not counted as done once it was undone."""
    found = rows(
        db,
        "select distinct po_no from autopilot_po_release where state = 'undone' and po_no = any(:nos)",
        nos=sorted(nos),
    )
    return {row["po_no"] for row in found}


def _undone_orders(
    db: Session, since: datetime, until: datetime, plant: str | None, may_read: Callable[[timeline.Record], bool]
) -> list[dict[str, Any]]:
    """The orders a person undid in the window: they stay on the page, with who undid them and why."""
    return [
        {
            "record": {"kind": "po", "ref": row["po_no"], "version": row["version"]},
            "value": str(round_money(row["taxable"])),
            "at": row["undo_at"],
            "by": row["who"],
            "reason": row["undo_reason"],
        }
        for row in rows(
            db,
            """
            select r.po_no, r.version, r.undo_at, r.undo_reason, p.taxable, u.display_name as who
            from autopilot_po_release r join po p on p.no = r.po_no
            left join user_profile u on r.undo_actor = 'user:' || u.user_id::text
            where r.state = 'undone' and r.undo_at >= :since and r.undo_at < :until
              and (cast(:plant as text) is null or p.ship_to_location = :plant)
            order by r.undo_at desc, r.po_no
            """,
            since=since,
            until=until,
            plant=plant,
        )
        if may_read(("po", row["po_no"]))
    ]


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


def _policy(db: Session, today: date) -> dict[str, Any]:
    policy = autopilot_policy.policy_in_force(db, today)
    used_count, used_value = autopilot_capacity._usage(db, today)
    return {
        "mode": "off" if not policy.enabled or autonomy.switch_is_on(db) else "trial" if policy.trial_mode else "on",
        "order_limit": str(policy.autopilot_limit),
        "daily_count": policy.daily_cap_count,
        "daily_value": str(policy.daily_cap_value),
        "used_count": used_count,
        "used_value": str(used_value),
        "undo_minutes": policy.undo_minutes,
    }


def _handoff_state(row: dict[str, Any], completed: datetime | None) -> str:
    status = row["task_status"]
    if row["resolved"] or (status and status not in {"open", "overdue"}):
        return "closed"
    if completed is not None and completed >= row["occurred_at"]:
        return "closed"
    return str(status or "open")


def _handoff_value(row: dict[str, Any]) -> str | None:
    code = "over_limit_request" if row["subject_type"] == "request" else "over_limit_po"
    taxable = _check(row, code).get("evidence", {}).get("taxable")
    return None if taxable is None else str(round_money(taxable))


def _hide_order_prices(db: Session, uid: int, entries: list[dict[str, Any]], records: list[dict[str, Any]]) -> bool:
    """Blank the value of every order the user may not see the price of (as on the order view).
    Returns False when any was blanked, so totals are withheld too."""
    reader = track.Reader(db, uid)
    complete = True
    for item in [*entries, *records]:
        record = item.get("record")
        if record and record["kind"] == "po" and item.get("value") is not None:
            if not reader.can_read_amount("po", record["ref"]):
                item["value"] = None
                complete = False
    return complete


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
        if row["subject_type"] == "invoice" and not invoices.can_read(db, uid, row["subject_ref"]):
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
        log = [
            *(
                row
                for row in rows(db, "select * from autopilot_log where id = any(:ids) order by id", ids=list(missing))
                if visible(row)
            ),
            *log,
        ]
    visible_records = {(record["kind"], record["ref"]) for row in log if (record := _record(row))}

    @cache
    def may_read(key: timeline.Record) -> bool:
        if key in visible_records:
            return True
        kind, ref = key
        subject = {"type": kind, "ref": ref}
        found = ai_feed.scope_of(db, subject)
        if found is None or (plant and plant != found["location"]):
            return False
        if admin or ai_feed.can_read(db, uid, subject):
            return True
        if kind == "mrp_run":
            return ai_feed.can_act_on(db, uid, subject, "mrp.release")
        return kind in {"request", "rfq", "po"} and any(
            ai_feed.can_act_on(db, uid, subject, right) for right in autopilot_visibility.DASHBOARD_PERMISSIONS
        )

    audit_rows = [
        event
        for event in timeline.audit_events(db, since, until)
        if may_read(timeline.audit_record(event))
        or (event["action"] == "stock_check.confirm" and may_read((event["entity"], event["entity_id"])))
    ]
    audited = {(action, event["entity_id"]) for event in audit_rows if (action := _completion(event))}
    awards = {
        event["entity_id"]: event["after"]["awards"]
        for event in audit_rows
        if _completion(event) == "rfq.award" and (event["after"] or {}).get("awards")
    }
    completed_at = {(event["action"], timeline.audit_record(event)): event["at"] for event in audit_rows}
    grouped = group(log, audited)
    gone = _undone_order_nos(db, {row["subject_ref"] for row in grouped["done"] if row["action"] in ORDER_ACTIONS})
    grouped["done"] = [
        row for row in grouped["done"] if row["action"] not in ORDER_ACTIONS or row["subject_ref"] not in gone
    ]
    receipts_matched_at = timeline.receipt_completions(
        db,
        [
            row["id"]
            for row in grouped["handed"]
            if row["action"] == "receipt.reconcile" and row["subject_type"] == "po"
        ],
    )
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
            "short_reason": _short_done(row),
            "at": row["done_at"],
            "details": f"Policy version {row['policy_revision']}",
            "passed": _passed(row),
        }
        for row in grouped["done"]
    ]
    handed = [
        {
            "action": row["action"],
            "what": STEP_WORDS.get(row["action"], row["action"]),
            "record": _record(row),
            "why": _stop_reason(row),
            "short_reason": _short_stop(row),
            "value": _handoff_value(row),
            "owner": row["owner_name"],
            "assigned_to_you": row["owner_id"] == uid,
            "since": row["task_since"] or row["first_at"],
            "at": row["occurred_at"],
            "state": _handoff_state(
                row,
                receipts_matched_at.get(row["id"])
                or completed_at.get((_COMPLETION_AUDITS.get(row["action"]), (row["subject_type"], row["subject_ref"]))),
            ),
            "details": _details(row),
            "passed": _passed(row),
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
    sent = {
        row["record"]["ref"]
        for row in done
        if row["action"] in {"po.issue", "po.send"} and row["record"] and row["record"]["kind"] == "po"
    }
    for order in _sent_orders(db, since, until, plant):
        no = order["no"]
        if no in sent or not may_read(("po", no)):
            continue
        sent.add(no)
        value = round_money(order["taxable"])
        done.append(
            {
                "action": "po.send",
                "what": DONE_WORDS["po.send"],
                "record": {"kind": "po", "ref": no, "version": order["version"]},
                "value": str(value),
                "at": order["sent_at"],
                "passed": [],
                "reason": "The issued order records Autopilot approval and supplier dispatch",
                "short_reason": "Issued and sent by Autopilot",
                "details": "",
            }
        )
        case_key = order["request_no"] or no
        by_case[case_key] = max(value, by_case.get(case_key, Decimal(0)))
    orders_sent = len(sent)
    rfqs_sent = sum(row["action"] == "rfq.send" for row in grouped["done"])
    oldest = min((item["since"] for item in handed if item["state"] != "closed"), default=None)
    chains, trails = _chains(db, done, handed, audit_rows, may_read)
    invoice_actions = _invoice_activity(db, uid, since, until, plant)
    strip = _strip(db, start, end, plant, orders_sent)
    for entry in invoice_actions:
        trails.setdefault(("invoice", entry["record"]["ref"]), []).append(
            {
                "label": "Match invoice",
                "progress": "done",
                "at": entry["at"],
                "reason": _trail_reason(entry),
            }
        )
    records = _records(db, [*done, *invoice_actions], handed, trails, today)
    # orders Autopilot has issued that are still in the undo window: live, whatever the period
    outgoing = [
        {
            "record": item["subject"],
            "value": item["value"],
            "expires_at": item["expires_at"],
            "can_undo": item["can_undo"],
        }
        for item in autopilot_visibility._outgoing(db, uid, now, admin, plant)  # noqa: SLF001 - the dashboard's own list
    ]
    undone = _undone_orders(db, since, until, plant, may_read)
    money = _hide_order_prices(db, uid, [*done, *handed, *outgoing, *undone], records)
    return {
        "period": period,
        "from": start,
        "to": end,
        "summary": {
            "done": len(done),
            "done_value": str(sum(by_case.values(), Decimal("0.00"))) if money else None,
            "handed": len(handed),
            "open": sum(item["state"] != "closed" for item in handed),
            "checks": len(checks),
        },
        "strip": {**strip, "orders_value": strip["orders_value"] if money else None},
        "policy": _policy(db, today),
        "figures": {
            "oldest_wait_minutes": None if oldest is None else max(0, (now - oldest) // timedelta(minutes=1)),
            "estimated_minutes_saved": rfqs_sent * RFQ_MINUTES + orders_sent * ORDER_MINUTES,
            "rfq_minutes": RFQ_MINUTES,
            "order_minutes": ORDER_MINUTES,
            "undone": sum(event["action"] == "autopilot.po_undo" for event in audit_rows),
        },
        "chains": chains,
        "records": records,
        "outgoing": outgoing,
        "undone": undone,
        "invoice_actions": len(invoice_actions),
        "invoice_stops": sum(entry["stopped"] for entry in invoice_actions),
        "done": done,
        "handed": handed,
        "checks": checks,
    }
