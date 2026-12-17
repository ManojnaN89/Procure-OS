"""Read-only production order detail for the Plan tracker."""

from collections import defaultdict
from datetime import date
from decimal import Decimal
from typing import TYPE_CHECKING, Any
from urllib.parse import quote, urlencode

from sqlalchemy.orm import Session

from p2p.formulas.deliveries import line_due
from p2p.formulas.money import format_qty
from p2p.formulas.words import count
from p2p.invoices.trace import People
from p2p.platform import public_url
from p2p.platform.activity_api import AUDIT_SQL, EVENTS
from p2p.platform.audit import _activity_actor
from p2p.platform.rows import rows
from p2p.requests import supply_dates

if TYPE_CHECKING:
    from p2p.platform.plan_progress import Part

ZERO = Decimal(0)
PO_STATUS = {
    "draft": "Draft",
    "submitted": "Awaiting approval",
    "approved": "Ready to send",
    "sent": "Sent",
    "acknowledged": "Accepted",
    "part_received": "Part received",
    "received": "Received",
    "closed": "Closed",
}
REQ_STATUS = {"submitted": "Awaiting approval", "pending": "Awaiting approval", "returned": "Sent back"}
ROUTES = {
    "mrp_run": "mrp",
    "stock_check": "store-check",
    "material_request": "material-requests",
    "request": "requisitions",
    "po": "purchase-orders",
    "goods_receipt": "receiving",
}
ORDER_EVENTS = {
    **{
        k: v
        for k, v in EVENTS.items()
        if k.startswith(("mrp.", "stock_check.", "material_request.", "request.", "po.", "grn."))
    },
    "erp.plan_change": "Updated the production order from the ERP",
    "po.promised_date_change": "Updated the supplier’s delivery date",
    "po.commitment": "Recorded the supplier’s commitment",
}
STOCK_UPDATES = {"stock_check.propose", "stock_check.resend", "stock_check.supersede"}


def _href(kind: str, no: str) -> str:
    return f"#/{ROUTES[kind]}/{quote(no, safe='')}"


def _iso(value: Any) -> str | None:
    return value.isoformat() if value is not None else None


def _pegged_orders(db: Session, ids: list[int]) -> list[dict[str, Any]]:
    if not ids:
        return []
    return rows(
        db,
        """
        select sp.mr_line_id, sp.qty as pegged_qty, p.no, p.status, p.buyer, p.created_at, p.sent_at,
               p.acknowledged_at, coalesce(v.trade_name, v.legal_name) as supplier,
               l.line_no as po_line_no, l.status as line_status, l.qty, l.uom, l.received_qty,
               l.promised_date, l.need_by
        from supply_peg sp join po p on p.no = sp.po_no
        join po_line l on l.po_no = sp.po_no and l.line_no = sp.po_line_no
        left join supplier v on v.code = p.supplier_code
        where sp.mr_line_id = any(:ids) and p.status not in ('cancelled', 'rejected')
        order by p.no, l.line_no
    """,
        ids=ids,
    )


def _activity(db: Session, refs: set[tuple[str, str]]) -> list[dict[str, Any]]:
    kinds, ids = zip(*sorted(refs), strict=True)
    events = []
    for a in rows(db, AUDIT_SQL, kinds=list(kinds), ids=list(ids), actions=list(ORDER_EVENTS)):
        action = a["action"]
        if action not in ORDER_EVENTS:
            continue
        kind, no = a["kind"], a["ref"]
        wording = ORDER_EVENTS[action]
        if action == "po.supplier_answer" and a["status"] == "accepted":
            wording = "Accepted the purchase order"
        events.append(
            {
                "key": action,
                "no": no,
                "href": _href(kind, no) if kind in ROUTES else "",
                "at": _iso(a["at"]),
                "who": a["supplier_name"] or _activity_actor(a),
                "text": wording,
                "stock_update": action in STOCK_UPDATES,
            }
        )
    return events


def _part(
    part: "Part",
    stock: Decimal | None,
    pegged: list[dict[str, Any]],
    cover: supply_dates.LineCover | None,
    people: People,
    today: date,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    mr = part.mr
    reserved = Decimal(mr["reserved_qty"] or 0) if mr else None
    allocated = (reserved or ZERO) + (Decimal(mr["issued_qty"] or 0) if mr else ZERO)
    ready = allocated >= part.need or bool(mr and mr["mr_status"] == "issued")
    pending = max(part.need - allocated, ZERO)
    purchase_rows: list[dict[str, Any]] = []
    supply: dict[tuple[str, int], Decimal] = defaultdict(Decimal)
    for incoming in cover.supply() if cover else []:
        if incoming["doc_type"] == "po":
            supply[incoming["doc_no"], incoming["line_no"]] += incoming["qty"]
    orders = {(p["no"], p["po_line_no"]): p for p in [*part.pos, *pegged] if p["line_status"] != "cancelled"}
    due_supply: list[tuple[date, Decimal]] = []
    committed = ZERO
    requests = {(b["request_no"], b["request_line_no"]): b for b in part.buys}
    po_requests = {(p["request_no"], p["request_line_no"]) for p in part.pos if p["line_status"] != "cancelled"}
    for key, p in orders.items():
        request_key = (p.get("request_no"), p.get("request_line_no"))
        req = requests.get(request_key)
        if req is None:
            linked = next((r for r in part.pos if (r["no"], r["po_line_no"]) == key), {})
            req = requests.get((linked.get("request_no"), linked.get("request_line_no")))
        assigned = p.get("pegged_qty", supply.get(key))
        expected, basis = line_due(p["promised_date"], p["need_by"])
        outstanding = p["line_status"] not in {"closed", "short_closed", "received"} and p["received_qty"] < p["qty"]
        if outstanding and p["sent_at"] and assigned:
            committed += assigned
            if expected:
                due_supply.append((expected, assigned))
        purchase_rows.append(
            {
                "no": p["no"],
                "kind": "po",
                "request_no": req["request_no"] if req else None,
                "for_order": format_qty(assigned) if assigned is not None else None,
                "ordered": format_qty(p["qty"]),
                "order_uom": p["uom"],
                "supplier": p["supplier"],
                "buyer": people.display(people(p["buyer"])),
                "status": PO_STATUS.get(p["status"], p["status"].replace("_", " ").capitalize()),
                "expected": _iso(expected) if outstanding else None,
                "expected_basis": basis if outstanding else None,
                "outstanding": outstanding,
                "need_by": _iso(part.need_by),
            }
        )
    for key, req in requests.items():
        if key not in po_requests:
            purchase_rows.append(
                {
                    "no": req["request_no"],
                    "kind": "request",
                    "for_order": format_qty(req["qty"]),
                    "status": REQ_STATUS.get(req["status"], req["status"].replace("_", " ").capitalize()),
                    "need_by": _iso(part.need_by),
                }
            )

    # The expected date is when the whole outstanding need is covered by dated, issued orders.
    expected = None
    remaining = pending
    for arrival, qty in sorted(due_supply):
        remaining -= qty
        if remaining <= ZERO:
            expected = arrival
            break
    late_days = (expected - part.need_by).days if expected and part.need_by else None
    risk = not ready and bool(
        (late_days is not None and late_days > 0) or part.overdue or (part.need_by and part.need_by < today)
    )
    status, tone = (
        ("Issued" if mr and mr["issued_qty"] >= part.need else "In stock", "approved")
        if ready
        else (f"{count(late_days, 'day')} late", "rejected")
        if late_days is not None and late_days > 0
        else ("Stock check to confirm", "waiting")
        if not expected and mr and mr["check_status"] in {"proposed", "confirming"}  # nothing is known to be short yet
        else ("Short", "rejected")
        if risk
        else ("Due on need-by", "waiting")
        if late_days == 0
        else ("On order", "sent")
        if expected
        else ("Awaiting supply", "waiting")
        if mr
        else ("Awaiting stock confirmation", "draft")
    )
    return {
        "item_code": part.item_code,
        "item_name": part.item_name,
        "need": format_qty(part.need),
        "uom": part.uom,
        "stock": format_qty(stock) if stock is not None else None,
        "set_aside": format_qty(reserved) if reserved is not None else None,
        "ready": ready,
        "set_aside_complete": reserved is not None and reserved >= part.need,
        "risk": risk,
        "status": status,
        "tone": tone,
        "expected": _iso(expected),
        "need_by": _iso(part.need_by),
        "documents": [p for p in purchase_rows if p["kind"] == "request" or p["outstanding"]],
        "bought": ready or committed >= pending,
    }, purchase_rows


def details(
    db: Session,
    order: dict[str, Any],
    parts: list["Part"],
    run: dict[str, Any] | None,
    today: date,
) -> dict[str, Any]:
    location, no = order["location_code"], order["order_no"]
    people = People(db)
    stock = (
        {
            r["item_code"]: Decimal(r["on_hand"])
            for r in rows(
                db,
                "select item_code, on_hand from stock_level where location_code = :loc and item_code = any(:items)",
                loc=location,
                items=[p.item_code for p in parts],
            )
        }
        if parts
        else {}
    )
    refs = {("production_order", no)}
    if run:
        refs.add(("mrp_run", run["no"]))
    material = [p.mr for p in parts if p.mr is not None]
    covers = (
        supply_dates.cover_by_date(
            db, [{"id": r["mr_line_id"], "need_by": r["need_by"], "location_code": location} for r in material], today
        )
        if material
        else {}
    )
    pegs = _pegged_orders(db, list(covers))
    shown: list[dict[str, Any]] = []
    purchases: list[dict[str, Any]] = []
    po_lines: dict[tuple[str, int], dict[str, Any]] = {}
    for part in parts:
        line_id = part.mr["mr_line_id"] if part.mr else None
        pegged = [p for p in pegs if p["mr_line_id"] == line_id]
        row, buys = _part(
            part, stock.get(part.item_code), pegged, covers.get(line_id) if line_id is not None else None, people, today
        )
        shown.append(row)
        purchases.extend({**b, "part": part.item_name, "uom": part.uom} for b in buys)
        for p in [*part.pos, *pegged]:
            po_lines[p["no"], p["po_line_no"]] = p
        refs.update((b["kind"], b["no"]) for b in buys)
        refs.update(("request", b["request_no"]) for b in buys if b.get("request_no"))
    shown.sort(key=lambda p: (p["ready"], not p["risk"], p["need_by"] or "", p["item_code"]))

    mrs = sorted({m["mr_no"] for m in material})
    refs.update(("material_request", mr) for mr in mrs)
    checks = (
        rows(
            db,
            """
        select no, status, confirmed_at, confirmed_by from stock_check
        where mr_no = any(:mrs) order by confirmed_at desc nulls last, id desc
    """,
            mrs=mrs,
        )
        if mrs
        else []
    )
    refs.update(("stock_check", c["no"]) for c in checks)
    receipts = (
        rows(
            db,
            """
        select distinct g.no, g.created_at, g.received_by
        from goods_receipt g join gr_line l on l.gr_no = g.no
        join unnest(cast(:pos as text[]), cast(:lines as int[])) k(no, line_no)
          on (k.no, k.line_no) = (l.po_no, l.po_line_no)
        where g.reversed_on is null order by g.created_at desc, g.no
    """,
            pos=[key[0] for key in po_lines],
            lines=[key[1] for key in po_lines],
        )
        if po_lines
        else []
    )
    refs.update(("goods_receipt", g["no"]) for g in receipts)
    events = _activity(db, refs)
    imported = {"at": _iso(order["loaded_at"]), "who": "ERP file", "text": "Imported production order", "no": no}
    events.insert(0, imported)
    ready = bool(shown) and all(p["ready"] for p in shown)
    po_records = {p["no"]: p for p in po_lines.values()}
    candidates = [
        (part, doc)
        for part in shown
        if part["risk"]
        for doc in part["documents"]
        if doc["kind"] == "po" and po_records[doc["no"]]["sent_at"]
    ]
    candidates.sort(key=lambda pair: (not _late_po(pair[1]), pair[0]["need_by"] or ""))
    expedite = None
    if candidates:
        blocker, doc = candidates[0]
        contact = _buyer_contact(db, no, po_records[doc["no"]], blocker["item_name"])
        expedite = {"no": doc["no"], "contact": contact}
    return {
        "product_code": order["product_code"],
        "source": order["source"],
        "imported_at": imported["at"],
        "mrp_no": run["no"] if run else None,
        "ready": ready,
        "parts": shown,
        "purchases": purchases,
        "events": events,
        "expedite": expedite,
        "trail": _trail(
            shown, imported, run, checks, po_records, receipts, events, people, has_requirements=bool(material)
        ),
    }


def _late_po(doc: dict[str, Any]) -> bool:
    return bool(doc["expected"] and doc["need_by"] and doc["expected"] > doc["need_by"])


def _buyer_contact(db: Session, order_no: str, po: dict[str, Any], item: str) -> str | None:
    if not po["buyer"]:
        return None
    matches = rows(
        db, "select email from org_user where code = :buyer or lower(email) = lower(:buyer) limit 1", buyer=po["buyer"]
    )
    if not matches or not (email := matches[0]["email"]):
        return None
    params = urlencode(
        {
            "subject": f"Expedite {po['no']} for {order_no}",
            "body": f"Could you expedite {item} on {po['no']} for production order {order_no}?\n\n"
            f"Purchase order: {public_url.url(_href('po', po['no']))}",
        },
        quote_via=quote,
    )
    return f"mailto:{quote(email, safe='@')}?{params}"


def _trail(
    parts: list[dict[str, Any]],
    imported: dict[str, Any],
    run: dict[str, Any] | None,
    checks: list[dict[str, Any]],
    pos: dict[str, dict[str, Any]],
    receipts: list[dict[str, Any]],
    events: list[dict[str, Any]],
    people: People,
    *,
    has_requirements: bool,
) -> list[dict[str, Any]]:
    def latest(key: str, no: str | None = None) -> dict[str, Any]:
        return next((e for e in reversed(events) if e.get("key") == key and (no is None or e.get("no") == no)), {})

    def step(
        name: str,
        done: bool,
        *,
        event: dict[str, Any] | None = None,
        href: str = "",
        progress: tuple[int, int] | None = None,
    ) -> dict[str, Any]:
        event = event or {}
        return {
            "name": name,
            "done": done,
            "at": event.get("at"),
            "who": event.get("who"),
            "href": href or event.get("href"),
            "progress": progress,
        }

    check = next((c for c in checks if c["status"] in {"confirmed", "corrected"}), None)
    po = max((p for p in pos.values() if p["sent_at"]), key=lambda p: p["sent_at"], default=None)
    gr = receipts[0] if receipts else None
    ready = sum(p["ready"] for p in parts)
    bought = sum(p["bought"] for p in parts)
    total = len(parts)
    mrp_href = _href("mrp_run", run["no"]) if run else ""
    released = bool(run and (run["status"] == "released" or run["released_at"]))
    planning = (
        [step("ERP components", True, event=imported)]
        if has_requirements and not released
        else [
            step(
                "MRP run",
                bool(run),
                event=latest("mrp.run") or {"at": _iso(run["run_at"] if run else None)},
                href=mrp_href,
            ),
            step(
                "Released",
                released,
                event=latest("mrp.release") or {"at": _iso(run["released_at"] if run else None)},
                href=mrp_href if released else "",
            ),
        ]
    )
    return [
        step("Imported", True, event=imported),
        *planning,
        step(
            "Store check",
            bool(check),
            event={
                "at": _iso(check["confirmed_at"]),
                "who": latest("stock_check.confirm", check["no"]).get("who")
                or people.display(people(check["confirmed_by"])),
            }
            if check
            else None,
            href=_href("stock_check", (check or checks[0])["no"]) if checks else "",
        ),
        step(
            "Parts bought",
            bool(total and bought == total),
            progress=(bought, total),
            event={"at": _iso(po["sent_at"]), "who": latest("po.send", po["no"]).get("who")} if po else None,
            href=_href("po", po["no"]) if po and len(pos) == 1 else "",
        ),
        step(
            "Parts received",
            bool(total and ready == total),
            progress=(ready, total),
            event={"at": _iso(gr["created_at"]), "who": people.display(people(gr["received_by"]))} if gr else None,
            href=_href("goods_receipt", gr["no"]) if gr else "",
        ),
        step("Ready to build", bool(total and ready == total)),
    ]
