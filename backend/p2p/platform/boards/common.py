"""What every role home board shares: a key figure, a queue row, a recommendation and a chart, the queue's order, and the
rows taken from the work lists that already exist (decisions, exceptions and the role's sections of the workspace).

Read only. Words are written here from the figures; nothing comes from a model.
"""

import re
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import Any
from urllib.parse import unquote, urlencode

from sqlalchemy.orm import Session

from p2p.formulas.boards import AMBER, RED
from p2p.formulas.calendar import BusinessCalendar
from p2p.formulas.money import format_inr, round_rupee
from p2p.formulas.words import place_words
from p2p.platform import reference, routing, workspace_api
from p2p.platform.permissions import SCREENS, can_any


@dataclass(frozen=True)
class Env:
    """Who the board is for and the day it is drawn on."""

    db: Session
    ctx: routing.TenantContext
    today: date
    calendar: BusinessCalendar
    places: dict[str | None, BusinessCalendar] = field(default_factory=dict, compare=False, repr=False)

    @property
    def uid(self) -> int:
        return self.ctx.user_id

    def place_calendar(self, place: str | None) -> BusinessCalendar:
        """The calendar of a place goods go to (its working week and holidays), read once per board."""
        if place not in self.places:
            self.places[place] = reference.calendar_for_location(self.db, place)
        return self.places[place]

    def can(self, *actions: str) -> bool:
        return can_any(self.db, self.uid, *actions)

    def may_read(self, screen: str) -> bool:
        return can_any(self.db, self.uid, *SCREENS[screen])


@dataclass
class Row:
    """One case in "Needs you now": what it is, its record, why it waits, an amount or a date, and one action."""

    title: str
    record: str = ""
    href: str = ""
    detail: str = ""
    reason: str = ""
    tone: str = ""
    amount: Decimal | None = None
    when: str = ""  # shown where the amount goes when there is none: "18 Dec"
    note: str = ""  # the small line under the amount or the date: "pay by 14 Dec", "first need-by"
    action: str = "Open"
    icon: str = "file-text"
    since: date | None = None
    links: list[dict[str, str]] = field(default_factory=list)  # other records named in the detail
    subject: str = ""
    priority_date: date | None = None
    due: date | None = None  # the date the case is due, in a column of its own when any row has one
    supplier: str = ""  # who the case is about, for the Supplier column (an invoice that is held, a supplier statement)

    def wire(self) -> dict[str, Any]:
        return {
            "title": self.title, "record": self.record, "href": self.href, "detail": self.detail,
            "reason": self.reason, "tone": self.tone,
            "amount": str(self.amount) if self.amount is not None else None,
            "when": self.when, "note": self.note, "action": self.action, "icon": self.icon,
            "since": self.since.isoformat() if self.since else None, "links": self.links,
            "due": self.due.isoformat() if self.due else None, "supplier": self.supplier,
        }  # fmt: skip


TONE_ORDER = {RED: 0, AMBER: 1, "": 2}


def ranked(rows: list[Row]) -> list[Row]:
    """Urgency first (red, amber, the rest), then the larger amount, then the older case."""
    return sorted(
        rows,
        key=lambda r: (
            TONE_ORDER.get(r.tone, 2),
            r.priority_date or date.max,
            -(r.amount or Decimal(0)),
            r.since or date.max,
            r.record,
        ),
    )


def merged(*groups: list[Row]) -> list[Row]:
    """The rows of several sources with each record once: the earlier source wins (boards list their own rows first)."""
    seen: set[str] = set()
    out: list[Row] = []
    for group in groups:
        for row in group:
            key = row.subject or row.record or row.title
            if key.lower().startswith("proposal "):
                key = key.lower()
            if key in seen:
                continue
            seen.add(key)
            out.append(row)
    return out


def plain_supplier(name: str) -> str:
    """A supplier's name in a sentence, as `SUPPLIER` writes it in SQL: without "Private Limited" and the like."""
    return re.sub(r"[ ,]+(private limited|pvt\.? ?ltd\.?|limited|ltd\.?)$", "", name, flags=re.IGNORECASE)


def supplier_name(alias: str = "s") -> str:
    """SQL for a supplier's name in a sentence: the trade name, else the legal name without "Private Limited"."""
    return (
        f"regexp_replace(coalesce({alias}.trade_name, {alias}.legal_name), "
        r"'[ ,]+(private limited|pvt\.? ?ltd\.?|limited|ltd\.?)$', '', 'i')"
    )


SUPPLIER = supplier_name()


def kpi(key: str, label: str, value: str, sub: str = "", tone: str = "", href: str = "") -> dict[str, str]:
    return {"key": key, "label": label, "value": value, "sub": sub, "tone": tone, "href": href}


def rec(area: str, figure: str, why: str, label: str, href: str) -> dict[str, str]:
    return {"area": area, "figure": figure, "why": why, "action": label, "href": href}


def inr(value: Any) -> str:
    """Whole rupees for a sentence: Rs 43,577 (the screens tidy the symbol)."""
    return format_inr(round_rupee(value))


def day(d: date | None, today: date | None = None) -> str:
    """A short date for a sentence: 18 Dec, with the year only when it is more than half a year away."""
    if d is None:
        return ""
    year = "" if today is None or abs((d - today).days) <= 180 else f" {d.year}"
    return f"{d.day} {d:%b}{year}"


def short_place(name: str) -> str:
    """A place's name for a sentence: "Plant, Chakan (Pune)" reads "Chakan plant", "Vadodara fabrication plant" reads
    "Vadodara"."""
    words = place_words(name)
    return words if words != name else name.split(" ")[0].rstrip(",")


def as_date(value: Any) -> date | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value)
    return date.fromisoformat(text[:10]) if len(text) >= 10 else None


def money(value: Any) -> Decimal | None:
    if value is None or value == "":
        return None
    try:
        return Decimal(str(value))
    except ArithmeticError:
        return None


def joined(names: list[str], limit: int = 3) -> str:
    """Up to `limit` names, then "and N more"."""
    shown = [n for n in names if n][:limit]
    rest = len([n for n in names if n]) - len(shown)
    return ", ".join(shown) + (f" and {rest} more" if rest > 0 else "")


# ---- rows from the work lists that already exist ----------------------------------------------------------------------

ACTIONS = {"store_check": "Confirm", "contract.activate": "Activate", "service_confirmation": "Confirm"}
ICONS = {
    "store_check": "clipboard-check", "request_approval": "file-text", "order_approval": "shopping-cart",
    "payment_run": "credit-card", "invoice.release_block": "receipt", "supplier.activate": "building-store",
}  # fmt: skip
# Sections a board already covers with its own rows (with dates and amounts), or that only inform.
INFORM_ONLY = {"to_receive", "rfq_wait", "rfq_award", "to_acknowledge", "restock", "to_source"}


def _proposal_key(proposal_id: Any) -> str:
    """How a proposal with no record of its own (a budget change) is told apart from the next one, whichever list names it."""
    return "" if proposal_id is None else f"proposal {proposal_id}"


def decision_rows(items: list[dict[str, Any]]) -> list[Row]:
    out = []
    for item in items:
        kind = str(item.get("kind") or "")
        label = str(item.get("kind_label") or "Decision")
        what = item.get("title") or item.get("what") or item.get("supplier_name")
        record = str(item.get("record") or "")
        href = str(item.get("link") or "")
        proposal = record.removeprefix("proposal ") if record.startswith("proposal ") else ""
        path = href.split("?", 1)[0].split("/")
        subject = (
            unquote(path[2])
            if proposal
            and len(path) == 3
            and path[1]
            in {
                "rfqs",
                "invoices",
                "purchase-orders",
                "payments",
            }
            else ""
        )
        if proposal and href in {"", "#/decisions", "#/rfqs", "#/budgets-period-close/budgets"}:
            href = f"#/decisions?proposal={proposal}"
        out.append(
            Row(
                title=f"{label}: {what}" if what else label,
                record=record,
                subject=str(item.get("subject") or subject or _proposal_key(item.get("proposal_id"))),
                href=href,
                detail=str(item.get("detail") or ""),
                reason=label,
                amount=money(item.get("value")) or None,
                when="" if money(item.get("value")) else day(as_date(item.get("due"))),
                note="due" if item.get("due") and not money(item.get("value")) else "",
                action=ACTIONS.get(kind, "Review"),
                icon=ICONS.get(kind, "checks"),
                since=as_date(item.get("since")),
            )
        )
    return out


def case_record(r: dict[str, Any]) -> str:
    """What a case is called in the Document column. A bank line and a supplier statement have only a number of their own,
    so they are named by what a person knows of them: the line's date and amount, the statement's supplier."""
    if r["kind"] == "bank_line":
        value = money(r.get("amount"))
        parts = ["Bank line", day(as_date(r.get("since"))), amount_words(value) if value is not None else ""]
        return " · ".join(part for part in parts if part)
    if r["kind"] == "statement_difference":
        return f"Statement · {plain_supplier(r['short_title'])}" if r.get("short_title") else "Statement"
    if r["kind"] == "autopilot_stop" and r.get(
        "record_no"
    ):  # the document a demand came from, not the platform's line id
        return str(r["record_no"])
    return str((r.get("subject") if r["kind"] == "proposal" else r.get("ref")) or "")


def case_subject(r: dict[str, Any]) -> str:
    """The key that keeps two cases of one kind apart when their names are alike (two bank lines of one day and amount)."""
    return f"{r['kind']} {r['ref']}" if r["kind"] in NAMED_BY_FACTS else ""


def amount_words(value: Decimal) -> str:
    """A rupee amount in a name: ₹4,380 (the paise only when there are some)."""
    return format_inr(value).replace("₹ ", "₹").removesuffix(".00")


NAMED_BY_FACTS = {"bank_line", "statement_difference"}
# a case's short title is the supplier for these kinds (for the others it is an item or a document title)
SUPPLIER_TITLE = {"invoice", "statement_difference"}


def exception_rows(rows: list[dict[str, Any]]) -> list[Row]:
    return [
        Row(
            title=str(r.get("title") or r.get("kind_title") or "Case"),
            record=case_record(r),
            href=exception_href(r),
            subject=str(r.get("subject") or (str(r["ref"]).lower() if r["kind"] == "proposal" else case_subject(r))),
            supplier=plain_supplier(str(r.get("short_title") or "")) if r["kind"] in SUPPLIER_TITLE else "",
            detail=str(r.get("issue") or r.get("reason") or ""),
            reason=str(r.get("kind_title") or ""),
            tone=AMBER if (r.get("age_days") or 0) > 2 else "",
            action="Review",
            icon="alert-circle",
            since=as_date(r.get("since")),
        )
        for r in rows
    ]


def exception_href(row: dict[str, Any]) -> str:
    href = str(row.get("link") or "")
    if href.removeprefix("#/").split("?", 1)[0].count("/") and not href.startswith("#/exceptions"):
        return href
    params = {"kind": row["kind"], "caseRef": row["ref"], "mine": "false"}
    if row.get("task_id") is not None:
        params["taskId"] = row["task_id"]
    return href if href.startswith("#/decisions?proposal=") else f"#/exceptions?{urlencode(params)}"


def section_rows(sections: list[dict[str, Any]], decisions: dict[str, Row] | None = None) -> list[Row]:
    out = []
    for section in sections:
        if section["key"] in INFORM_ONLY:
            continue
        for r in section["rows"]:
            proposal = f"proposal {r['proposal_id']}" if r.get("proposal_id") is not None else ""
            decision = (decisions or {}).get(proposal)
            out.append(
                Row(
                    title=f"{section['title']}: {r['label']}" if r["label"] != r["id"] else str(section["title"]),
                    record=str(r["id"]) if str(r["id"]).count("-") else "",
                    href=decision.href if decision else str(r["link"] or section["link"]),
                    subject=str(r.get("subject") or proposal),
                    detail=str(r.get("sub") or ""),
                    reason=str(section["title"]),
                    action="Open",
                    since=as_date(r.get("since")),
                )
            )
    return out


def existing_work(env: Env, *, sections: bool = True) -> list[Row]:
    """This person's decisions, own exceptions and workspace sections, as rows (through the routes' own functions, so
    every filter they apply is kept)."""
    decisions = workspace_api.decisions_inbox(env.db, env.ctx)["items"]
    cases = workspace_api.exception_list(env.db, env.ctx, mine=True)["rows"]
    listed = workspace_api.workspace(env.db, env.ctx, full=True)["sections"] if sections else []
    rows = decision_rows(decisions)
    return merged(rows, exception_rows(cases), section_rows(listed, {r.record: r for r in rows}))
