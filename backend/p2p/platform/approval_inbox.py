"""The approval inbox as one table, for the people who decide (the Manager first): every decision waiting for this person,
one row each, with its type, what it is about, who asked, the value, the due date, the working days it has waited and the
one word that says what to do next. Read only: the rows come from `decisions.inbox` (through the workspace's own
function), so the menu badge, the bell, the dashboard card and this table are one count.

A row opens the decision page (`approval_decision.py`); a kind with no decision page of its own opens its record.
"""

import re
from collections import defaultdict
from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy.orm import Session

from p2p.approvals import rules as approval_rules
from p2p.formulas import approvals as rules
from p2p.formulas.words import count
from p2p.platform import routing
from p2p.platform.rows import rows as _rows

REQUISITION, PURCHASE_ORDER, AWARD, BUDGET_CHANGE, STOCK_CHECK, SUPPLIER = (
    "requisition", "purchase_order", "award", "budget_change", "stock_check", "supplier",
)  # fmt: skip
PRICE_CHANGE = "price_change"
LABELS = {
    REQUISITION: "Requisition", PURCHASE_ORDER: "Purchase order", AWARD: "Award", BUDGET_CHANGE: "Budget change",
    STOCK_CHECK: "Stock check", SUPPLIER: "Supplier", PRICE_CHANGE: "Price change",
}  # fmt: skip
TAB_LABELS = {
    REQUISITION: "Requisitions", PURCHASE_ORDER: "Purchase orders", AWARD: "Awards", BUDGET_CHANGE: "Budget changes",
    STOCK_CHECK: "Stock checks", SUPPLIER: "Suppliers", PRICE_CHANGE: "Price changes",
}  # fmt: skip
AWARDS = {"award", "rfq.award_short", "rfq.award_approve"}
SUPPLIER_KINDS = {"supplier.check", "supplier.activate"}
PRICE_KINDS = {"po.supplier_price", "po.invoice_price", "po.accept_variance"}
# the kinds whose decision page opens in this app (the rest open their record, with their own controls)
PROPOSAL_PAGE = "proposal"
ASKED = re.compile(r"asked by (.+)$", re.IGNORECASE)


def classify(item: dict[str, Any]) -> tuple[str, str, str]:
    """(type key, type label, ref in the decision page's address) of one decision."""
    kind = str(item["kind"])
    if kind == "request_approval":
        return REQUISITION, LABELS[REQUISITION], str(item["record"])
    if kind == "order_approval":
        return PURCHASE_ORDER, LABELS[PURCHASE_ORDER], str(item["record"])
    if kind in AWARDS:
        return AWARD, LABELS[AWARD], str(item.get("rfq_no") or item["record"])
    if kind == "budget.adjust":
        return BUDGET_CHANGE, LABELS[BUDGET_CHANGE], str(item["proposal_id"])
    if kind == "store_check":
        return STOCK_CHECK, LABELS[STOCK_CHECK], str(item["record"])
    if kind in SUPPLIER_KINDS:
        return SUPPLIER, LABELS[SUPPLIER], str(item["record"])
    if kind in PRICE_KINDS and item.get("proposal_id") is not None:
        return PRICE_CHANGE, LABELS[PRICE_CHANGE], str(item["proposal_id"])
    return kind, str(item["kind_label"]), str(item["proposal_id"]) if item.get("proposal_id") is not None else ""


def address(type_key: str, ref: str) -> str:
    return f"#/decision/{type_key}/{ref}"


def _requests(db: Session, numbers: list[str]) -> dict[str, dict[str, Any]]:
    if not numbers:
        return {}
    out: dict[str, dict[str, Any]] = {
        r["no"]: {**r, "lines": []}
        for r in _rows(
            db,
            "select r.no, r.need_by, r.budget_check, r.rule_code, r.rule_version from request r where r.no = any(:n)",
            n=numbers,
        )
    }
    for line in _rows(
        db,
        "select l.request_no, coalesce(i.name, l.free_text, l.item_code) as name, l.est_source "
        "from request_line l left join item i on i.code = l.item_code "
        "where l.request_no = any(:n) and l.status <> 'cancelled' order by l.request_no, l.line_no",
        n=numbers,
    ):
        out[line["request_no"]]["lines"].append(line)
    return out


def _orders(db: Session, numbers: list[str]) -> dict[str, dict[str, Any]]:
    if not numbers:
        return {}
    return {
        r["no"]: r
        for r in _rows(
            db,
            "select p.no, p.rule_code, p.rule_version, coalesce(nullif(s.trade_name, ''), s.legal_name) as supplier, "
            "b.name as buyer, "
            "(select min(coalesce(l.promised_date, l.need_by)) from po_line l where l.po_no = p.no "
            "and l.status <> 'cancelled') as due "
            "from po p join supplier s on s.code = p.supplier_code left join org_user b on b.code = p.buyer "
            "where p.no = any(:n)",
            n=numbers,
        )
    }


def _rfqs(db: Session, numbers: list[str]) -> dict[str, dict[str, Any]]:
    if not numbers:
        return {}
    return {
        r["no"]: r
        for r in _rows(
            db,
            "select f.no, (select min(l.need_by) from rfq_line l where l.rfq_no = f.no) as due, "
            "coalesce(o.name, u.display_name) as proposer, w.rule_code, w.rule_version "
            "from rfq f left join lateral (select d.proposed_by, d.rule_code, d.rule_version from award_decision d "
            " where d.rfq_no = f.no and d.status = 'waiting' order by d.id desc limit 1) w on true "
            "left join org_user o on o.code = w.proposed_by "
            "left join user_profile u on u.user_id = case when w.proposed_by ~ '^[0-9]{1,9}$' "
            " then cast(w.proposed_by as integer) end "
            "where f.no = any(:n)",
            n=numbers,
        )
    }


def _checks(db: Session, numbers: list[str]) -> dict[str, dict[str, Any]]:
    if not numbers:
        return {}
    return {
        r["no"]: r
        for r in _rows(
            db,
            "select c.no, "
            "(select count(*) from stock_check_line l where l.check_id = c.id) as lines, "
            "(select count(*) from stock_check_line l where l.check_id = c.id and l.uncovered > 0) as short, "
            "(select min(l.need_by) from stock_check_line l where l.check_id = c.id and l.uncovered > 0) as due "
            "from stock_check c where c.no = any(:n)",
            n=numbers,
        )
    }


def _budget_changes(db: Session, ids: list[str]) -> dict[str, str]:
    """Whose budget changes ('Packing'); the amount is in the Value column."""
    if not ids:
        return {}
    return {
        str(r["id"]): str(r["name"])
        for r in _rows(
            db,
            "select p.id, coalesce(c.name, l.name) as name from proposal p "
            "left join cost_centre c on c.code = p.payload->'from'->>'cost_centre_code' "
            "left join location l on l.code = p.payload->'from'->>'location_code' where p.id = any(:i)",
            i=[int(i) for i in ids],
        )
        if r["name"]
    }


def _budget_numbers(db: Session, ids: list[str]) -> dict[str, str]:
    """A budget change's BC number (one made before the series existed has none)."""
    if not ids:
        return {}
    return {
        str(r["id"]): str(r["n"])
        for r in _rows(
            db, "select id, payload->>'number' as n from proposal where id = any(:i)", i=[int(i) for i in ids]
        )
        if r["n"]
    }


def _first(names: list[str], limit: int = 1) -> str:
    shown = [n for n in names if n][:limit]
    rest = len([n for n in names if n]) - len(shown)
    return ", ".join(shown) + (f" and {count(rest, 'more line')}" if rest > 0 else "")


def entries(db: Session, ctx: routing.TenantContext) -> list[dict[str, Any]]:
    """Every decision waiting for this person, oldest first, one row each. The one function behind the badge, the bell,
    the dashboard card and the table."""
    from p2p.platform import workspace_api  # noqa: PLC0415 - the workspace builds on the platform

    items: list[dict[str, Any]] = workspace_api.decisions_inbox(db, ctx)["items"]
    # a supplier whose checks are done and who may be activated appears once, as the activation
    activating = {str(i["record"]) for i in items if i["kind"] == "supplier.activate"}
    items = [i for i in items if not (i["kind"] == "supplier.check" and str(i["record"]) in activating)]
    typed = [(i, *classify(i)) for i in items]
    requests = _requests(db, [r for i, t, _, r in typed if t == REQUISITION])
    orders = _orders(db, [r for i, t, _, r in typed if t == PURCHASE_ORDER])
    rfqs = _rfqs(db, [r for i, t, _, r in typed if t == AWARD])
    checks = _checks(db, [r for i, t, _, r in typed if t == STOCK_CHECK])
    budgets = _budget_changes(db, [r for i, t, _, r in typed if t == BUDGET_CHANGE])
    numbers = _budget_numbers(db, [r for i, t, _, r in typed if t == BUDGET_CHANGE])
    out = []
    for item, type_key, type_label, ref in typed:
        if type_key == BUDGET_CHANGE:
            item = {**item, "budget_no": numbers.get(ref)}
        row = _row(item, type_key, type_label, ref, requests, orders, rfqs, checks, budgets)
        found = {REQUISITION: ("request", requests), PURCHASE_ORDER: ("po", orders), AWARD: ("po", rfqs)}.get(type_key)
        doc = (found[1].get(ref) or {}) if found else {}
        rule = approval_rules.rule_words(db, found[0], doc.get("rule_code"), doc.get("rule_version")) if found else {}
        out.append(row | {"why": rule.get("rule_band") or why_words(item, type_key), "rule": rule.get("rule_label")})
    return out


WHY = {
    BUDGET_CHANGE: "Budget change",
    STOCK_CHECK: "Shortfall to buy",
    SUPPLIER: "Checks passed",
    PRICE_CHANGE: "Price above the order",
}


def why_words(item: dict[str, Any], type_key: str) -> str:
    """The words in "Why with you" for a decision no value band put here: what it is, in two or three words."""
    if type_key == AWARD:
        return "Fails a must-have" if "must-have" in str(item.get("what") or "") else "Too few quotes"
    if item["kind"] == "supplier.check":
        return "Checks to do"
    return WHY.get(type_key) or str(item.get("kind_label") or "")


def _row(
    item: dict[str, Any],
    type_key: str,
    type_label: str,
    ref: str,
    requests: dict[str, dict[str, Any]],
    orders: dict[str, dict[str, Any]],
    rfqs: dict[str, dict[str, Any]],
    checks: dict[str, dict[str, Any]],
    budgets: dict[str, str],
) -> dict[str, Any]:
    asked = ASKED.search(str(item.get("detail") or ""))
    what: str = str(item.get("title") or item.get("what") or "")
    by: str = asked.group(1) if asked else ""
    due: Any = item.get("due")
    safe = False
    page = type_key in {REQUISITION, PURCHASE_ORDER, AWARD, BUDGET_CHANGE, STOCK_CHECK, SUPPLIER, PRICE_CHANGE} or (
        item.get("proposal_id") is not None and item["kind"] != "payment_run.approve"
    )
    if type_key == REQUISITION and ref in requests:
        r = requests[ref]
        what = _first([ln["name"] for ln in r["lines"]])
        by = str(item.get("requester") or "").split(" · ")[-1]
        due = r["need_by"]
        safe = rules.request_within_policy(
            [str(b.get("status")) for b in r["budget_check"] or []], [ln["est_source"] for ln in r["lines"]]
        )
    elif type_key == PURCHASE_ORDER and ref in orders:
        o = orders[ref]
        what, by, due = str(o["supplier"]), str(o["buyer"] or ""), o["due"]
    elif type_key == AWARD:
        what = str(item.get("supplier_name") or what)
        by = by or str((rfqs.get(ref) or {}).get("proposer") or "")
        due = (rfqs.get(ref) or {}).get("due")
    elif type_key == STOCK_CHECK and ref in checks:
        c = checks[ref]
        what = f"{count(int(c['lines']), 'line')}, {int(c['short'])} short"
        by, due, safe = "Store team", c["due"], True
    elif type_key == SUPPLIER:
        what = str(item.get("title") or item.get("what") or ref)
    elif type_key == BUDGET_CHANGE:
        what = budgets.get(ref) or str(item.get("what") or "")
    value = item.get("value")
    return {
        "type": type_key,
        "type_label": type_label,
        "kind": item["kind"],
        "ref": ref,
        "doc_no": _doc_no(item, type_key, ref),
        "what": what,
        "requested_by": by,
        "value": None if value in (None, "") else str(Decimal(str(value))),
        "due": due.isoformat() if isinstance(due, date) else (str(due)[:10] if due else None),
        "waiting": int(item.get("age_days") or 0),
        "action": "Approve" if safe else "Review",
        "bulk": safe,
        "proposal_id": item.get("proposal_id"),
        "href": address(type_key, ref) if page and ref else str(item.get("link") or ""),
    }


def _doc_no(item: dict[str, Any], type_key: str, ref: str) -> str:
    if type_key in {BUDGET_CHANGE, PRICE_CHANGE} or (not ref or ref.isdigit()):
        if type_key == BUDGET_CHANGE and item.get("budget_no"):
            return str(item["budget_no"])
        return (
            f"Proposal {item['proposal_id']}" if item.get("proposal_id") is not None else str(item.get("record") or "")
        )
    return ref


def tabs(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One tab per kind of decision that has any, in the agreed order, then "All" last."""
    counts: dict[str, int] = defaultdict(int)
    labels: dict[str, str] = {}
    for row in rows:
        counts[row["type"]] += 1
        labels[row["type"]] = TAB_LABELS.get(row["type"], row["type_label"])
    order = [t for t in rules.TYPE_ORDER if t in counts] + sorted(t for t in counts if t not in rules.TYPE_ORDER)
    return [
        *({"key": t, "label": labels[t], "count": counts[t]} for t in order),
        {"key": "all", "label": "All", "count": len(rows)},
    ]


def inbox(db: Session, ctx: routing.TenantContext) -> dict[str, Any]:
    rows = entries(db, ctx)
    return {"total": len(rows), "tabs": tabs(rows), "rows": rows}
