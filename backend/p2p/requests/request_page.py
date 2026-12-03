"""What the purchase request page reads besides the request's own fields: how the request was raised, why it waits, the
budget before and after it, for each line the way it is bought (the stored sourcing decision once there is one, else the
route sourcing would give it today) with the likely suppliers, the last price paid and why that quantity was asked for,
the records it led to, a summary and checks written from the figures (no model), and one history.

Read only. Routes, estimates and money come from the same code the MRP run page uses (`mrp.buy_preview`)."""

import re
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy.orm import Session

from p2p.approvals import workflow as approvals
from p2p.formulas import buying_route as br
from p2p.formulas.kpis import working_days_between
from p2p.formulas.money import PAISE, format_qty, round_money
from p2p.formulas.words import count
from p2p.mrp.buy_preview import Buying, Route, describe, likely_suppliers, route_of, short_name, supplier_word
from p2p.mrp.run_page import money
from p2p.orders.quotes import last_paid
from p2p.platform import reference
from p2p.platform.rows import rows
from p2p.receiving import quality_steps
from p2p.sourcing import route as buying_route
from p2p.sourcing import service as sourcing

AUTOPILOT_OUTCOME = {
    "allow": "done by Autopilot",
    "stop": "sent for human review",
    "trial": "trial only: a person decides",
    "external": "left to the ERP",
    "disabled": "Autopilot is off",
}


@dataclass(frozen=True)
class Origin:
    kind: str  # reorder, mrp, store_check, production, forward_buy, assistant or person
    label: str  # the first step of the trail
    ref: str | None  # the record it opens: an MRP run, a store check, an order, a forward buy
    by: str  # who raised it: a person's name, Automatic or Autopilot
    words: str  # how it was raised, for the header

    def as_json(self) -> dict[str, Any]:
        return {"kind": self.kind, "label": self.label, "ref": self.ref, "by": self.by, "words": self.words}


def _iso(value: datetime | date | None) -> str | None:
    return value.isoformat() if value else None


def _spoken(justification: Any) -> str:
    """The requester's own words, without the notes the checks wrote in brackets."""
    return re.sub(r"\s*\[[^\]]*\]", "", str(justification or "")).strip()


def origin(db: Session, head: dict[str, Any]) -> Origin:
    """How the request came about, from where it was made (its source reference and the material requests behind it)."""
    ref = str(head.get("source_ref") or "")
    person = head.get("requester_name")
    created = rows(
        db,
        "select actor_id from audit_event where entity = 'request' and entity_id = :n "
        "and action = 'request.create' order by id limit 1",
        n=head["no"],
    )
    autopilot = bool(created) and created[0]["actor_id"] == "autopilot"
    material = rows(
        db,
        "select distinct h.source_kind, h.order_no from material_request_buy b "
        "join material_request_line m on m.id = b.mr_line_id join material_request h on h.no = m.mr_no "
        "where b.request_no = :n order by h.order_no",
        n=head["no"],
    )
    automatic = "Autopilot" if autopilot else "Automatic"
    reorder = "Stock below reorder point"
    if ref.startswith("replenishment:"):
        if person and not autopilot:
            return Origin("reorder", reorder, None, person, f"Raised by {person} from the stock check")
        return Origin("reorder", reorder, None, automatic, "Raised automatically by the daily reorder run")
    mrp = next((m for m in material if m["source_kind"] == "mrp"), None)
    if mrp is not None:
        run = str(mrp["order_no"]).split("/")[0]
        return Origin("mrp", "MRP run", run, automatic, f"Raised by the release of MRP run {run}")
    if head.get("stock_check_no"):
        check = str(head["stock_check_no"])
        return Origin("store_check", "Store check", check, automatic, f"Raised by store check {check}")
    if material and material[0]["source_kind"] != "manual":
        order = str(material[0]["order_no"])
        return Origin("production", "Production order", order, automatic, f"Raised for production order {order}")
    if ref.startswith("FB-"):
        return Origin("forward_buy", "Forward buy", ref[3:], automatic, "Raised from an approved forward buy")
    who = person or ("Autopilot" if autopilot else "Planning")
    if ref.startswith("assistant:"):
        return Origin("assistant", "Asked in plain words", None, who, f"Raised by {who} with the assistant")
    return Origin("person", "Request by a person", None, who, f"Raised by {who}")


def _auto_band(db: Session, on: date) -> Decimal | None:
    """The top of the band of purchase requests the company approves automatically, if it has one for any request."""
    found = rows(
        db,
        "select max_value from approval_rule where document = 'request' and approver_chain = 'auto' and min_value = 0 "
        "and effective_from <= :d and (effective_to is null or effective_to >= :d) "
        "and coalesce(category_code, 'ANY') = 'ANY' and coalesce(department_code, 'ANY') = 'ANY' "
        "and coalesce(location_code, 'ANY') = 'ANY' order by version desc limit 1",
        d=on,
    )
    return Decimal(found[0]["max_value"]) if found and found[0]["max_value"] is not None else None


def _band_floor(db: Session, code: str | None, version: int | None) -> Decimal | None:
    """Where the band of the rule a request was given starts (its lower bound is inclusive to the paisa)."""
    if not code or version is None:
        return None
    found = rows(
        db,
        "select min_value from approval_rule where document = 'request' and rule_code = :c and version = :v",
        c=code,
        v=version,
    )
    if not found or not found[0]["min_value"]:
        return None
    return Decimal(found[0]["min_value"]) - PAISE


def waiting(
    db: Session, head: dict[str, Any], steps: list[dict[str, Any]], can_act: bool, auto: Decimal | None
) -> dict[str, Any] | None:
    """Who the request waits for and why, in words; None unless it waits for an approval."""
    step = next((s for s in steps if s["status"] == "pending"), None)
    if head["status"] != "submitted" or step is None:
        return None
    name = step["delegate_name"] or step["approver_name"] or step["approver"]
    who = "you" if can_act else name
    total = Decimal(head["total_value"])
    code = step["rule_code"] or head["rule_code"]
    floor = _band_floor(db, code, step["rule_version"] or head["rule_version"])
    if floor is not None:
        reason = f"With {who} because the estimate, {money(total)}, is above {money(floor)} (rule {code})"
        if auto is not None and auto == floor:
            reason += f"; up to {money(auto)} it is approved automatically"
    else:
        route = approvals.current_route(db, steps, head["rule_code"], head["rule_version"]) or ""
        reason = route.rstrip(".").replace(f"With {name} ", f"With {who} ", 1)
    return {
        "name": name,
        "role": step["designation"] or str(step["role"] or "").replace("_", " ").capitalize() or None,
        "you": can_act,
        "reason": reason,
    }


def budgets(checks: list[dict[str, Any]], line_count: int) -> list[dict[str, Any]]:
    """Each account the request is charged to with a budget: spent and committed before, this request, and what is
    left after (the three add up to the budget), from the check the request was decided by."""
    out = []
    for check in checks:
        if check.get("budget") is None:
            continue
        budget, before, this = Decimal(check["budget"]), Decimal(check["committed"]), Decimal(check["requested"])
        holder = check.get("location_name") if check.get("level") == "location" else check.get("holder")
        out.append(
            {
                "account": " ".join(p for p in (check.get("gl_code"), check.get("gl_name")) if p),
                "holder": holder or check.get("location_name"),
                "period": check.get("period"),
                "budget": str(budget),
                "before": str(before),
                "this": str(this),
                "after": str(round_money(budget - before - this)),
                "used_pct": check.get("used_pct"),
                "status": check.get("status"),
                "policy": check.get("policy"),
                "policy_words": "warn: a request above budget still comes to the approver, marked in red"
                if check.get("policy") != "block"
                else "block: a request above budget cannot be approved until the budget is raised",
                "covers": check.get("covers") or count(line_count, "line"),
            }
        )
    order = {"over": 0, "warn": 1}
    return sorted(out, key=lambda b: order.get(str(b["status"]), 2))


def short_reason(reason: str) -> str:
    """A stored sourcing reason for one table cell: without the list of route tests that failed ('(failed: ...)') and
    the leading 'quotation: '; the decision keeps the whole of it."""
    start = reason.find(" (failed:")
    if start >= 0:
        depth, end = 0, len(reason)
        for i in range(start + 1, len(reason)):
            depth += {"(": 1, ")": -1}.get(reason[i], 0)
            if depth == 0:
                end = i + 1
                break
        reason = reason[:start] + reason[end:]
    return reason.removeprefix("quotation: ").strip()


def _stored_route(db: Session, line: dict[str, Any], today: date) -> Route:
    """The route sourcing chose for a line, labelled as the preview labels it, with the decision's own reason."""
    kind = line["route"] or {"contract": "contract", "direct": "reorder", "manual": "reorder"}.get(
        line["method"], "rfq"
    )
    outcome = sourcing.LineOutcome(
        line["line_no"],
        line["item_code"],
        line["name"],
        Decimal(line["qty"]),
        line["uom"],
        line["method"],
        line["decision_reason"] or "",
        supplier_code=line["supplier_code"],
        contract_code=line["contract_code"],
        route="reorder" if kind == "best_vendor" else kind,
        min_quotes=int(line["min_quotes"] or 0),
        needs_agreement=bool(line["needs_agreement"]),
        checks=tuple(br.Check(c["test"], bool(c["passed"]), c["detail"]) for c in line["checks"] or []),
    )
    rule = buying_route.rule_for(db, line["category"], line["decided_on"] or today)
    described = describe(outcome, rule, supplier_word(db, line["supplier_code"]))
    reason = (
        short_reason(sourcing.quotation_reason(line["decision_reason"], line["min_quotes"]) or "") or described.reason
    )
    label = described.label.replace("Direct reorder", "Best supplier", 1) if kind == "best_vendor" else described.label
    return Route(described.kind, described.quotes, described.supplier, described.contract, label, reason)


def _quantity_reason(head: dict[str, Any], line: dict[str, Any], who: Origin, sources: list[dict[str, Any]]) -> str:
    """Why this quantity was asked for: the reorder settings, the orders it is for, or the requester's own words."""
    qty = f"{format_qty(line['qty'])} {line['uom']}"
    if who.kind == "reorder" and line["reason"]:
        return f"{line['reason']} → {qty}"
    parts = [
        f"{s['order_no'] or s['material_request']}: {s['asked']} {s['uom']} needed, {s['reserved']} set aside from stock"
        for s in sources
        if not s.get("stock") and not s.get("cancelled")
    ]
    if parts:
        return "; ".join(parts) + f" → buy {qty}"
    words = line["reason"] or _spoken(head.get("justification"))
    asked = f"Asked for by {who.by}" if who.kind in ("person", "assistant") else who.words
    return f"{asked}: “{words}”" if words else asked


def lines(
    db: Session, head: dict[str, Any], who: Origin, today: date, sources: dict[int, list[dict[str, Any]]]
) -> dict[int, dict[str, Any]]:
    """For each line: how it is bought, the likely suppliers, the last price paid and why that quantity."""
    found = rows(
        db,
        "select rl.line_no, rl.item_code, coalesce(i.name, rl.free_text) as name, rl.qty, rl.uom, rl.est_price, "
        "rl.reason, rl.status, i.standard_price, coalesce(nullif(rl.category_code, ''), i.category_code) as category, "
        "coalesce(rl.delivery_location, r.ship_to_location) as delivery_location, d.method, d.route, d.min_quotes, "
        "d.supplier_code, d.contract_code, d.reason as decision_reason, d.rfq_no, d.checks, d.needs_agreement, "
        "d.decided_on, (select p.po_no from po_line p where p.request_no = rl.request_no "
        "and p.request_line_no = rl.line_no and p.status <> 'cancelled' limit 1) as po_no "
        "from request_line rl join request r on r.no = rl.request_no left join item i on i.code = rl.item_code "
        "left join sourcing_decision d on d.request_no = rl.request_no and d.line_no = rl.line_no "
        "where rl.request_no = :n order by rl.line_no",
        n=head["no"],
    )
    paid = last_paid(db, [ln["item_code"] for ln in found if ln["item_code"]])
    router = buying_route.Router(db, today)
    out: dict[int, dict[str, Any]] = {}
    for line in found:
        value = round_money(line["qty"] * line["est_price"]) if line["est_price"] is not None else None
        if line["method"]:  # sourcing has decided: the route it chose, with its reason
            route: Route | None = _stored_route(db, line, today)
            likely, _ = likely_suppliers(db, line["item_code"], line["uom"], today, line["delivery_location"])
        elif line["status"] == "open" and head["status"] not in ("cancelled", "rejected", "closed"):
            _, route, likely = route_of(
                db,
                router,
                {
                    **{k: line[k] for k in ("line_no", "item_code", "name", "qty", "uom", "est_price")},
                    "standard_price": line["standard_price"],
                    "category": line["category"],
                    "delivery_location": line["delivery_location"],
                },
                today,
                emergency=head.get("priority") == "emergency",
            )
        else:
            route, likely = None, []
        last = paid.get(line["item_code"]) if line["item_code"] else None
        out[int(line["line_no"])] = {
            "route": {
                **route.as_json(),
                "decided": bool(line["method"]),
                "rfq_no": line["rfq_no"],
                "po_no": line["po_no"],
            }
            if route
            else None,
            "estimate_value": str(value) if value is not None else None,
            "category": line["category"],
            "likely_suppliers": likely,
            "last_paid": str(last[0]) if last else None,
            "qty_reason": _quantity_reason(head, line, who, sources.get(int(line["line_no"]), [])),
            "name": line["name"],
            "qty": format_qty(line["qty"]),
            "uom": line["uom"],
            "status": line["status"],
        }
    return out


def trail(db: Session, documents: list[dict[str, Any]]) -> dict[str, Any]:
    """The RFQs, purchase orders and goods receipts this request led to, for the trail and the history."""
    rfq_nos = [d["no"] for d in documents if d["kind"] == "rfq"]
    po_nos = [d["no"] for d in documents if d["kind"] == "po"]
    rfqs = (
        rows(
            db,
            "select q.no, q.status, q.created_at, q.sent_at, (select count(*) from rfq_supplier s where s.rfq_no = q.no) "
            "as suppliers, (select count(distinct supplier_code) from quote x where x.rfq_no = q.no) as quotes "
            "from rfq q where q.no = any(:n) order by q.created_at, q.no",
            n=rfq_nos,
        )
        if rfq_nos
        else []
    )
    pos = (
        rows(
            db,
            "select p.no, p.status, p.created_at, p.sent_at, coalesce(s.trade_name, s.legal_name, p.supplier_code) "
            "as supplier from po p left join supplier s on s.code = p.supplier_code "
            "where p.no = any(:n) and p.status <> 'cancelled' order by p.created_at, p.no",
            n=po_nos,
        )
        if po_nos
        else []
    )
    receipts = (
        rows(
            db,
            "select no, po_no, status, created_at from goods_receipt where po_no = any(:p) order by created_at, no",
            p=po_nos,
        )
        if po_nos
        else []
    )
    return {
        "rfqs": [
            {
                "no": r["no"],
                "status": r["status"],
                "suppliers": int(r["suppliers"]),
                "quotes": int(r["quotes"]),
                "created_at": _iso(r["created_at"]),
                "sent_at": _iso(r["sent_at"]),
            }
            for r in rfqs
        ],
        "pos": [
            {
                "no": p["no"],
                "status": p["status"],
                "supplier": short_name(p["supplier"], p["no"]),
                "created_at": _iso(p["created_at"]),
                "sent_at": _iso(p["sent_at"]),
            }
            for p in pos
        ],
        "receipts": [
            {"no": g["no"], "po_no": g["po_no"], "status": g["status"], "created_at": _iso(g["created_at"])}
            for g in receipts
        ],
    }


def _line_words(fields: dict[str, Any], waits: bool) -> str:
    """How one line is bought, as the summary says it."""
    route = fields["route"]
    if route is None:
        return "is no longer bought" if fields["status"] == "cancelled" else "has no buying route"
    kind = route["kind"]
    if route["po_no"]:
        return f"is on {route['po_no']}"
    if kind == "contract":
        when = "once it is approved" if waits else "at once"
        return f"goes to {route['supplier']} under contract {route['contract']}: the PO is made automatically {when}"
    if kind == "rfq":
        rfq = f" ({route['rfq_no']})" if route["rfq_no"] else ""
        why = (
            "because it has never been bought"
            if fields["last_paid"] is None
            else f"because {route['reason'].split('; ')[0]}"
        )
        return f"needs a quote from {count(route['quotes'] or 1, 'supplier')}{rfq}, {why}"
    if kind == "manual":
        return "needs a buyer to find a supplier, as no supplier and price are on file"
    return f"is bought directly ({route['label']})"


def _why(who: Origin, place: str, items: str, words: list[str], justification: Any) -> str:
    if who.kind == "reorder":
        aim = "its maximum" if all("maximum" in w for w in words) else "its reorder level"
        return (
            f"{items} fell below the reorder point at {place}, so the reorder run asked for enough to bring each "
            f"back to {aim}."
        )
    if who.kind == "mrp":
        return f"MRP run {who.ref} found {items} short at {place} for production, so its release asked for them."
    if who.kind == "store_check":
        return f"Store check {who.ref} found {items} short at {place}."
    if who.kind == "production":
        return f"Production order {who.ref} needs {items} at {place} that stock does not cover."
    said = _spoken(justification)
    return f"{who.by} asked for {items} at {place}" + (f": “{said}”." if said else ".")


def _checks(
    head: dict[str, Any],
    who: Origin,
    words: list[str],
    budget: list[dict[str, Any]],
    duplicates: list[dict[str, Any]],
    auto: Decimal | None,
    approved_by: str | None,
    wait: dict[str, Any] | None,
) -> list[dict[str, str]]:
    """The checks behind the decision, each a tick (pass), a warning (warn) or a failure (fail), from the figures."""
    checks: list[dict[str, str]] = []
    draft = head["status"] in ("draft", "returned")
    if budget:
        b = budget[0]
        used = f"{_pct(b['used_pct'])}% used after this" if b["used_pct"] is not None else "usage unknown"
        over = Decimal(b["before"]) + Decimal(b["this"]) - Decimal(b["budget"])
        tone, title = {
            "over": ("fail", f"Over budget by {money(over)}"),
            "warn": ("warn", "Budget nearly used"),
        }.get(str(b["status"]), ("pass", "Budget has room"))
        checks.append({"tone": tone, "title": title, "detail": used})
    elif not draft:
        checks.append({"tone": "warn", "title": "No budget set for these lines", "detail": "not checked"})
    if head.get("rule_code"):
        rule = f"{head['rule_code']} v{head['rule_version']}"
        checks.append({"tone": "pass", "title": "Approval rule found", "detail": rule})
    elif not draft:
        checks.append({"tone": "warn", "title": "No approval rule recorded", "detail": "ask an administrator"})
    if who.kind == "reorder":
        upto = "up to the maximum stock" if all("maximum" in w for w in words) else "by the reorder settings"
        checks.append({"tone": "pass", "title": "Quantities follow the reorder settings", "detail": upto})
    elif who.kind == "mrp":
        checks.append(
            {"tone": "pass", "title": "Quantities come from the MRP run", "detail": "net of stock and supply"}
        )
    else:
        repeat = [d["other_request"] for d in duplicates if not d.get("overridden")]
        checks.append(
            {"tone": "warn", "title": "Possibly a repeat", "detail": "of " + ", ".join(repeat)}
            if repeat
            else {"tone": "pass", "title": "No similar open request", "detail": "checked when it was raised"}
        )
    total = Decimal(head["total_value"])
    if auto is not None and total > auto:
        if wait:
            decided = "needs you" if wait["you"] else f"needs {wait['name']}"
        elif approved_by and approved_by != "policy":
            decided = f"approved by {approved_by}"
        else:
            decided = "needs a person"
        detail = f"{money(total)} against {money(auto)}: {decided}"
        checks.append({"tone": "warn", "title": "Above the automatic limit", "detail": detail})
    elif auto is not None:
        done = "approved automatically" if approved_by == "policy" else "approved without a person"
        checks.append({"tone": "pass", "title": "Within the automatic limit", "detail": f"up to {money(auto)}: {done}"})
    return checks


def summary(
    head: dict[str, Any],
    who: Origin,
    place: str,
    fields: dict[int, dict[str, Any]],
    budget: list[dict[str, Any]],
    duplicates: list[dict[str, Any]],
    auto: Decimal | None,
    approved_by: str | None,
    wait: dict[str, Any] | None,
) -> dict[str, Any]:
    """What was asked, why, and how each line is bought, and the checks behind the decision, from the figures."""
    live = [f for f in fields.values() if f["status"] != "cancelled"]
    words = [str(f["qty_reason"]) for f in live]
    why = _why(who, place, count(len(live), "item"), words, head.get("justification"))
    waits = head["status"] in ("draft", "returned", "submitted")
    parts = [
        {
            "name": f["name"],
            "figures": f"{f['qty']} {f['uom']}"
            + (f", {money(Decimal(f['estimate_value']))}" if f["estimate_value"] else ""),
            "text": _line_words(f, waits),
        }
        for f in live
    ]
    checks = _checks(head, who, words, budget, duplicates, auto, approved_by, wait)
    return {"why": why[:1].upper() + why[1:], "lines": parts, "checks": checks}


def _pct(value: Any) -> str:
    return str(value).rstrip("0").rstrip(".") if "." in str(value) else str(value)


def _autopilot(db: Session, no: str) -> list[dict[str, Any]]:
    """What Autopilot checked on this request, in words."""
    words = {
        "no_budget": ("budget passed", "no budget room"),
        "unclear_rule": ("rule found", "rule unclear"),
        "duplicate": ("no duplicate", "a possible duplicate"),
        "stale_data": ("ERP data fresh", "ERP data stale"),
    }
    out = []
    for row in rows(
        db,
        "select action, occurred_at, policy_revision, decision, checks, reason_text from autopilot_log "
        "where subject_type = 'request' and subject_ref = :n and phase = 'decision' order by id",
        n=no,
    ):
        said = []
        for check in row["checks"] or []:
            code, status = check.get("code"), check.get("status")
            if status == "skip":
                continue
            if code in ("over_limit_request", "over_limit_po"):
                limit = (check.get("evidence") or {}).get("limit")
                amount = money(Decimal(str(limit))) if limit is not None else "the"
                said.append(f"within the {amount} limit" if status == "pass" else f"above the {amount} limit")
            elif code in words:
                said.append(words[code][0 if status == "pass" else 1])
        action = {"request.approve": "checked it", "request.create": "checked the new request"}.get(
            row["action"], f"checked {str(row['action']).replace('.', ' ')}"
        )
        outcome = AUTOPILOT_OUTCOME.get(row["decision"], row["decision"])
        out.append(
            {
                "title": f"Autopilot {action}",
                "by": ", ".join(said) or row["reason_text"],
                "at": _iso(row["occurred_at"]),
                "detail": f"Autopilot policy v{row['policy_revision']} · {outcome}",
                "now": False,
            }
        )
    return out


def _event(title: str, by: str, at: str | None, detail: str = "") -> dict[str, Any]:
    return {"title": title, "by": by, "at": at, "detail": detail, "now": False}


def history(
    db: Session,
    head: dict[str, Any],
    who: Origin,
    approved_by: str | None,
    wait: dict[str, Any] | None,
    records: dict[str, Any],
) -> list[dict[str, Any]]:
    """One timeline of who did what and why: raised, submitted, Autopilot's checks, each approval decision, the RFQs,
    orders and receipts it led to, and who it waits for now."""
    no = head["no"]
    raised_by = {"reorder": "Reorder run", "mrp": "MRP release", "store_check": "Store check"}.get(who.kind, who.by)
    by = "System" if who.by == "Automatic" else who.by
    spoken = _spoken(head.get("justification"))
    events = [_event(f"{raised_by} raised the request", by, _iso(head["created_at"]), spoken)]
    created, submitted = head["created_at"], head.get("submitted_at")
    if submitted and (submitted - created).total_seconds() > 60:
        events.append(_event("Submitted for approval", by, _iso(submitted)))
    events += _autopilot(db, no)
    verbs = {"approved": "Approved", "rejected": "Rejected", "returned": "Sent back"}
    for step in rows(
        db,
        "select s.status, s.acted_at, s.comment, u.name, coalesce(u.designation, s.role) as role from approval_step s "
        "left join org_user u on u.code = coalesce(s.acted_by, s.delegate, s.approver) where s.request_no = :n "
        "and s.acted_at is not null and s.status in ('approved', 'rejected', 'returned') order by s.acted_at, s.id",
        n=no,
    ):
        title = f"{verbs[step['status']]} by {step['name'] or 'the approver'}"
        role = str(step["role"] or "").replace("_", " ")
        events.append(_event(title, role, _iso(step["acted_at"]), step["comment"] or ""))
    if approved_by == "policy" and head.get("decided_at"):
        rule = f"rule {head['rule_code']} v{head['rule_version']}" if head.get("rule_code") else "the approval rules"
        events.append(_event("Approved automatically", rule, _iso(head["decided_at"])))
    for row in rows(
        db,
        "select action, at, reason from audit_event where entity = 'request' and entity_id = :n "
        "and action in ('request.withdraw', 'request.cancel') order by id",
        n=no,
    ):
        title = "Withdrawn" if row["action"] == "request.withdraw" else "Cancelled"
        events.append(_event(title, "", _iso(row["at"]), row["reason"] or ""))
    for rfq in records["rfqs"]:
        events.append(_event(f"{rfq['no']} made", "Sourcing", rfq["created_at"]))
        if rfq["sent_at"]:
            sent = f"{rfq['no']} sent to {count(rfq['suppliers'], 'supplier')}"
            events.append(_event(sent, "Buyer", rfq["sent_at"]))
    for po in records["pos"]:
        events.append(_event(f"{po['no']} made for {po['supplier']}", "Ordering", po["created_at"]))
        if po["sent_at"]:
            events.append(_event(f"{po['no']} sent to {po['supplier']}", "Ordering", po["sent_at"]))
    for grn in records["receipts"]:
        events.append(_event(f"Goods received on {grn['no']}", "Store", grn["created_at"]))
    events.sort(key=lambda e: str(e["at"] or ""))
    if wait:
        events.append({**_event(f"Waiting for {wait['name']}", wait["role"] or "", _iso(submitted)), "now": True})
    return events


def page(
    db: Session,
    head: dict[str, Any],
    *,
    place: str,
    steps: list[dict[str, Any]],
    budget_checks: list[dict[str, Any]],
    documents: list[dict[str, Any]],
    sources: dict[int, list[dict[str, Any]]],
    duplicates: list[dict[str, Any]],
    can_act: bool,
    approved_by: str | None,
    today: date,
) -> dict[str, Any]:
    """Everything the request page adds to the request's own fields."""
    who = origin(db, head)
    auto = _auto_band(db, today)
    wait = waiting(db, head, steps, can_act, auto)
    fields = lines(db, head, who, today, sources)
    budget = budgets(budget_checks, len(fields))
    records = trail(db, documents)
    records["quality"] = quality_steps.steps(quality_steps.for_requests(db, [head["no"]]))
    buying = Buying({n: f for n, f in fields.items() if f["route"]}, [])
    need_by = head.get("need_by")
    calendar = reference.calendar_for_location(db, head.get("ship_to_location"))
    return {
        "origin": who.as_json(),
        "waiting": wait,
        "department": head.get("requester_label"),
        # who approved, by name, and the role of the last approval step (the trail's approval step)
        "approved_by": approvals.name_of(db, approved_by) if approved_by and approved_by != "policy" else approved_by,
        "approver_role": next(
            (s["designation"] or str(s["role"] or "").replace("_", " ").capitalize() for s in reversed(steps)), None
        ),
        "auto_limit": str(auto) if auto is not None else None,
        "need_by_days": working_days_between(today, need_by, calendar) if need_by else None,
        "need_by_past": bool(need_by and need_by < today),
        "lines": {str(n): f for n, f in fields.items()},
        "buying": buying.summary(),
        "budget": budget,
        "trail": records,
        "summary": summary(head, who, place, fields, budget, duplicates, auto, approved_by, wait),
        "history": history(db, head, who, approved_by, wait, records),
    }
