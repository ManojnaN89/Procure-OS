"""The Requests to buy list in words: one short line per request of how its lines are bought ('2 contract · 13 by RFQ
(5 RFQs)'; before sourcing, the route the versioned rule would give them: 'will be: 1 contract · 1 by RFQ') and its
next step ('Award 3 RFQs · first by 18 Dec', 'PO sent · waiting for Vantara').

Read only. The stored sourcing decisions after sourcing, `buy_preview.route_of` before it; what came in and the quality
check from `receiving.quality_steps`. A fixed handful of queries for the whole list: the preview's facts are read in
one query per kind for all its lines (`Router.preload`), then decided line by line as before."""

from dataclasses import dataclass, field
from datetime import date
from typing import Any

from sqlalchemy.orm import Session

from p2p.formulas.words import count
from p2p.mrp.buy_preview import Route, first_step, route_of, short_name
from p2p.mrp.run_page import day
from p2p.platform.read_memo import reading_once
from p2p.platform.rows import rows
from p2p.receiving import quality_steps
from p2p.sourcing import route as buying_route

# the order the kinds are read in, and their words
KINDS = (
    ("contract", "contract"),
    ("reorder", "direct"),
    ("single_source", "single source"),
    ("emergency", "emergency"),
    ("rfq", "by RFQ"),
    ("manual", "buyer to source"),
    ("open", "not routed"),
)
OPEN_REQUEST = ("submitted", "approved")


def kind_of(route: str | None, method: str | None) -> str:
    """A line's way of buying for the list, from a stored decision (route and method) or a preview's route kind."""
    if method == "manual" or route == "manual":
        return "manual"
    if route in ("contract", "rfq", "single_source", "emergency"):
        return str(route)
    if route in ("reorder", "best_vendor") or method == "direct":
        return "reorder"
    return "contract" if method == "contract" else "rfq"


def route_words(kinds: list[str], rfqs: int) -> str:
    """'2 contract · 13 by RFQ (5 RFQs)', '1 by RFQ': how many lines go each way, and the RFQs when lines share them."""
    parts = []
    for kind, words in KINDS:
        n = kinds.count(kind)
        if n:
            parts.append(f"{n} {words}" + (f" ({count(rfqs, 'RFQ')})" if kind == "rfq" and rfqs and n > 1 else ""))
    return " · ".join(parts)


@dataclass
class _Request:
    no: str
    status: str
    waiting_for: str | None
    emergency: bool
    lines: list[dict[str, Any]] = field(default_factory=list)
    rfqs: dict[str, dict[str, Any]] = field(default_factory=dict)
    pos: dict[str, dict[str, Any]] = field(default_factory=dict)
    po_lines: set[tuple[str, int]] = field(default_factory=set)
    po_due: dict[str, date] = field(default_factory=dict)  # the earliest date a line of each order is due
    previews: dict[int, Route] = field(default_factory=dict)  # the route sourcing would give a line, by line number

    def preview(self, db: Session, router: buying_route.Router, line: dict[str, Any], today: date) -> Route:
        if line["line_no"] not in self.previews:
            self.previews[line["line_no"]] = route_of(db, router, line, today, emergency=self.emergency)[1]
        return self.previews[line["line_no"]]


def summaries(db: Session, requests: list[dict[str, Any]], today: date, *, routes: bool) -> dict[str, dict[str, Any]]:
    """For each request (rows with no, status, waiting_for and priority): `route_words` when `routes` is asked, and
    `next_step` for a request waiting for approval or approved (None otherwise: the screen words drafts itself)."""
    found = {
        str(r["no"]): _Request(str(r["no"]), str(r["status"]), r.get("waiting_for"), r.get("priority") == "emergency")
        for r in requests
    }
    numbers = sorted(found)
    if not numbers:
        return {}
    for line in rows(db, _LINES, n=numbers):
        found[str(line["request_no"])].lines.append(line)
    live = [no for no, r in found.items() if r.status in ("approved", "closed")]
    if live:
        for rfq in rows(db, _RFQS, n=live, today=today):
            found[str(rfq["request_no"])].rfqs[str(rfq["no"])] = rfq
        for po in rows(db, _POS, n=live):
            request = found[str(po["request_no"])]
            request.pos.setdefault(str(po["no"]), po)
            request.po_lines.add((str(po["no"]), int(po["line_no"])))
            if po["due"] and (str(po["no"]) not in request.po_due or po["due"] < request.po_due[str(po["no"])]):
                request.po_due[str(po["no"])] = po["due"]
    checked = {
        (c.po_no, c.line_no): c for c in quality_steps.for_lines(db, {k for r in found.values() for k in r.po_lines})
    }
    router = buying_route.Router(db, today) if routes else None
    mrp = {str(r["request_no"]) for r in rows(db, _FROM_MRP, n=numbers)} if routes else set()
    heads = {str(r["no"]): r for r in requests}
    out: dict[str, dict[str, Any]] = {}
    with reading_once(db):  # the previews read the same rules, documents and contracts for every line
        if router is not None:
            router.preload([ln for r in found.values() for ln in r.lines])
        for no, request in found.items():
            lines = [checked[k] for k in sorted(request.po_lines) if k in checked]
            out[no] = {"next_step": _next(request, lines)} | _action(request)
            if router is not None:
                out[no] |= {
                    "route_words": _route(db, router, request, today),
                    "asked_by": asked_by(heads[no], no in mrp),
                    "buy_step": _buy_step(db, router, request, today),
                    "quotes": _quotes(request),
                    "orders": _orders(request),
                }
    return out


def asked_by(head: dict[str, Any], from_mrp: bool) -> str | None:
    """'MRP release', 'Automatic reorder', else None: the screen names the person (or the store check) itself."""
    if from_mrp:
        return "MRP release"
    if str(head.get("source_ref") or "").startswith("replenishment:") and not head.get("requester_name"):
        return "Automatic reorder"
    return None


def _route(db: Session, router: buying_route.Router, request: _Request, today: date) -> str:
    """The stored decisions once sourcing has run; before it, the preview of an open request; else 'Not routed yet'."""
    lines = [ln for ln in request.lines if ln["status"] != "cancelled"]
    if any(ln["method"] for ln in lines):
        kinds = [kind_of(ln["route"], ln["method"]) if ln["method"] else "open" for ln in lines]
        rfqs = len({ln["rfq_no"] for ln in lines if ln["rfq_no"]})
        return route_words(kinds, rfqs)
    if request.status not in OPEN_REQUEST or not lines:
        return "Not routed yet"
    previews = [request.preview(db, router, ln, today) for ln in lines]
    kinds = [kind_of(p.kind, None) for p in previews]
    # sourcing makes one RFQ per category at a delivery place (D44)
    rfqs = len({(ln["category"], ln["delivery_location"]) for ln, k in zip(lines, kinds, strict=True) if k == "rfq"})
    return "will be: " + route_words(kinds, rfqs)


def _buy_step(db: Session, router: buying_route.Router, request: _Request, today: date) -> str | None:
    """The buyer's step on the lines still to source ('Create RFQ', 'Ask Manager', 'Create PO'; the first of them when
    the lines go different ways, as the dashboard names it); None when no line waits for sourcing."""
    if _action(request)["action"] != "source":
        return None
    waiting = [ln for ln in request.lines if ln["status"] == "open" and not ln["method"]]
    return first_step(request.preview(db, router, ln, today).step for ln in waiting)


def _quotes(request: _Request) -> dict[str, Any] | None:
    """The quotation requests of the list's Quotes column: quotes in of suppliers asked, the first closing date of those
    still open, and how many are ready to award or wait for the award's approval. None without a quotation request."""
    rfqs = list(request.rfqs.values())
    if not rfqs:
        return None
    closes = sorted(q["due_date"] for q in rfqs if q["status"] == "sent" and q["due_date"])
    return {
        "in": sum(int(q["quotes_in"]) for q in rfqs),
        "asked": sum(int(q["asked"]) for q in rfqs),
        "closes": closes[0].isoformat() if closes else None,
        "ready": sum(1 for q in rfqs if q["to_award"]),
        "proposed": sum(1 for q in rfqs if q["status"] == "award_proposed"),
        "draft": sum(1 for q in rfqs if q["status"] == "draft"),
    }


def _orders(request: _Request) -> list[dict[str, Any]]:
    """The live orders of the list's Delivery column and its Follow up: number, status, whether the supplier confirmed,
    and the earliest date a line is due."""
    return [
        {
            "no": no,
            "status": str(po["status"]),
            "confirmed": po["acknowledged_at"] is not None,
            "due": request.po_due[no].isoformat() if no in request.po_due else None,
            "supplier": short_name(po["supplier"], str(po["supplier_code"])),
        }
        for no, po in sorted(request.pos.items())
    ]


def _next(request: _Request, lines: list[quality_steps.LineCheck]) -> str | None:
    """What happens next, in the order the work flows: approval, sourcing, RFQs, orders, the goods, the quality check."""
    if request.status == "submitted":
        return f"Waiting for {request.waiting_for}" if request.waiting_for else "Waiting for approval"
    if request.status not in ("approved", "closed"):
        return None
    open_lines = [ln for ln in request.lines if ln["status"] == "open" and not ln["method"]]
    rfqs = list(request.rfqs.values())
    pos = list(request.pos.values())
    if open_lines and request.status == "approved" and not pos:
        return "Buyer to choose how to buy"
    if to_send := [q for q in rfqs if q["status"] == "draft"]:
        return f"Send {count(len(to_send), 'RFQ')}"
    if to_award := [q for q in rfqs if q["to_award"]]:
        dates = sorted(q["need_by"] for q in to_award if q["need_by"])
        when = f" · {'first by' if len(dates) > 1 else 'by'} {day(dates[0].isoformat())}" if dates else ""
        return f"Award {count(len(to_award), 'RFQ')}{when}"
    if proposed := [q for q in rfqs if q["status"] == "award_proposed"]:
        return f"Award of {count(len(proposed), 'RFQ')} waiting for approval"
    if quoting := [q for q in rfqs if q["status"] == "sent"]:
        return f"Waiting for quotes on {count(len(quoting), 'RFQ')}"
    if not pos:
        manual = [ln for ln in request.lines if ln["method"] == "manual" and ln["status"] == "open"]
        if manual:
            return f"Buyer to source {count(len(manual), 'line')}"
        return "Buyer to make the PO" if any(ln["method"] for ln in request.lines) else None
    for statuses, words in ((("draft", "submitted"), "waiting for approval"), (("approved",), "to send")):
        if waiting := [p for p in pos if p["status"] in statuses]:
            return f"{waiting[0]['no']} {words}" + (
                f" and {count(len(waiting) - 1, 'more', 'more')}" if len(waiting) > 1 else ""
            )
    if sent := [p for p in pos if p["status"] == "sent" and p["acknowledged_at"] is None]:
        names = list(dict.fromkeys(short_name(p["supplier"], str(p["supplier_code"])) for p in sent))
        return f"PO sent · waiting for {names[0]}" + (
            f" and {count(len(names) - 1, 'more', 'more')}" if len(names) > 1 else ""
        )
    steps = quality_steps.steps(lines)
    if any(ln.waiting for ln in lines):
        return str(steps["quality"]["lines"][0])
    if lines and not steps["stock"]["done"]:
        if not any(ln.received for ln in lines):
            due = sorted(p["due"] for p in pos if p["due"])
            names = list(dict.fromkeys(short_name(p["supplier"], str(p["supplier_code"])) for p in pos))
            return (
                f"Delivery due {day(due[0].isoformat())} · {names[0]}" if due else f"Waiting for {names[0]} to deliver"
            )
        return str(steps["stock"]["lines"][0])
    return "All accepted into stock" if lines else None


def _action(request: _Request) -> dict[str, Any]:
    """The one step the buyer takes on this request, for the list's one-word button: `action` is source, send, compare,
    remind or order (None when it waits on someone else), `action_rfqs` the RFQs it concerns."""
    none: dict[str, Any] = {"action": None, "action_rfqs": []}
    if request.status != "approved":
        return none
    rfqs = list(request.rfqs.values())
    if any(ln["status"] == "open" and not ln["method"] for ln in request.lines) and not request.pos:
        return {"action": "source", "action_rfqs": []}
    for kind, picked in (
        ("send", [q for q in rfqs if q["status"] == "draft"]),
        ("compare", [q for q in rfqs if q["to_award"]]),
        ("remind", [q for q in rfqs if q["status"] == "sent"]),
    ):
        if picked:
            return {"action": kind, "action_rfqs": sorted(str(q["no"]) for q in picked)}
    if rfqs or request.pos:
        return none
    if any(ln["method"] and ln["method"] != "manual" for ln in request.lines):
        return {"action": "order", "action_rfqs": []}
    return none


_FROM_MRP = """
    select distinct b.request_no from material_request_buy b join material_request_line m on m.id = b.mr_line_id
    join material_request h on h.no = m.mr_no where b.request_no = any(:n) and h.source_kind = 'mrp'
"""

_LINES = """
    select rl.request_no, rl.line_no, rl.item_code, coalesce(i.name, rl.free_text) as name, rl.qty, rl.uom,
           rl.est_price, rl.status, i.standard_price,
           coalesce(nullif(rl.category_code, ''), i.category_code) as category,
           coalesce(rl.delivery_location, r.ship_to_location) as delivery_location,
           d.method, d.route, d.rfq_no
    from request_line rl join request r on r.no = rl.request_no left join item i on i.code = rl.item_code
    left join sourcing_decision d on d.request_no = rl.request_no and d.line_no = rl.line_no
    where rl.request_no = any(:n) order by rl.request_no, rl.line_no
"""

# an RFQ is ready to award once a quote is in and every supplier asked has answered or the closing date has passed
_RFQS = """
    select distinct on (x.request_no, q.no) x.request_no, q.no, q.status, q.due_date,
           (select min(l.need_by) from rfq_line l where l.rfq_no = q.no) as need_by,
           quotes.n as quotes_in, asked.n as asked,
           q.status = 'sent' and quotes.n > 0 and (q.due_date < :today or quotes.n >= asked.n) as to_award
    from (
        select request_no, rfq_no from sourcing_decision where request_no = any(:n) and rfq_no is not null
        union select request_no, rfq_no from rfq_line where request_no = any(:n)
    ) x join rfq q on q.no = x.rfq_no
    cross join lateral (select count(distinct supplier_code) as n from quote where rfq_no = q.no) quotes
    cross join lateral (
        select count(*) as n from rfq_supplier s where s.rfq_no = q.no and not coalesce(s.declined, false)
    ) asked
    where q.status not in ('cancelled', 'closed')
"""

_POS = """
    select refs.request_no, p.no, refs.line_no, p.status, p.supplier_code, p.acknowledged_at,
           coalesce(v.trade_name, v.legal_name) as supplier, coalesce(pl.promised_date, pl.need_by) as due
    from (
        select l.request_no, l.po_no, l.line_no from po_line l where l.request_no = any(:n) and l.status <> 'cancelled'
        union
        select s.request_no, s.po_no, s.po_line_no from po_line_source s
        where s.request_no = any(:n) and s.status <> 'cancelled'
    ) refs
    join po p on p.no = refs.po_no join po_line pl on pl.po_no = refs.po_no and pl.line_no = refs.line_no
    left join supplier v on v.code = p.supplier_code
    where p.status not in ('cancelled', 'rejected')
    order by p.no, refs.line_no
"""
