"""The order trace: from any one document, the whole chain it belongs to, end to end, with dates, quantities, amounts and
who acted. Read only; it follows the links the tables already keep.

Production order -> material request -> purchase request (material_request_buy) -> quotation request (rfq_line) ->
purchase order (po_line_source: every request line a line serves, WP10) -> goods receipt / service entry -> invoice
(invoice_line, credit notes by ref_invoice_no) -> payment (payment_allocation, advances by po_no).

A consolidated order line serves several request lines. The request and order hops therefore read `po_line_source`, and
each order, receipt, invoice and payment names the sources it serves, so the chain reads the same from either end.
"""

import re
from collections import defaultdict
from collections.abc import Iterable
from decimal import Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.formulas.words import count
from p2p.invoices import runs as payment_runs

D = Decimal
# what a number can be, and where to look for it (the first table that has it wins)
KINDS = (
    ("production_order", "select order_no from production_order where order_no = :n limit 1"),
    ("material_request", "select no from material_request where no = :n"),
    ("request", "select no from request where no = :n"),
    ("rfq", "select no from rfq where no = :n"),
    ("po", "select no from po where no = :n"),
    ("goods_receipt", "select no from goods_receipt where no = :n"),
    ("service_entry", "select no from service_entry where no = :n"),
    ("invoice", "select no from invoice where no = :n"),
    ("payment", "select no from payment where no = :n"),
    ("payment_run", "select no from payment_run where no = :n"),
)
STAGES = (
    ("production_order", "Production orders"),
    ("material_request", "Material requests"),
    ("request", "Purchase requests"),
    ("rfq", "Quotation requests"),
    ("po", "Purchase orders"),
    ("goods_receipt", "Goods receipts"),
    ("inspection", "Inspection results"),
    ("supplier_return", "Returns to the supplier"),
    ("service_entry", "Service entries"),
    ("invoice", "Invoices"),
    ("payment", "Payments"),
    ("payment_run", "Payment runs"),
)


class People:
    """Names for who acted: an organisation person's code (U03) or a login's number."""

    def __init__(self, db: Session) -> None:
        self.names = {str(code): name for code, name in db.execute(text("select code, name from org_user")) if name}
        self.names.update(
            {str(uid): name for uid, name in db.execute(text("select user_id, display_name from user_profile")) if name}
        )
        self.display_names = set(self.names.values())

    def __call__(self, who: Any) -> str | None:
        return None if who in (None, "") else self.names.get(str(who).removeprefix("user:"), str(who))

    def display(self, who: str | None) -> str | None:
        if who in self.display_names:
            return who
        if who and who.casefold().split(":", 1)[0] in {"system", "service", "policy"}:
            return "System"
        return None


def kind_of(db: Session, no: str) -> str | None:
    for kind, sql in KINDS:
        if db.execute(text(sql), {"n": no}).first():
            return kind
    return None


def expand_number(db: Session, number: str) -> str | None:
    """The one document a short number ('PO-12', 'GRN-3': the series and the sequence only) can mean, else None when
    none or several do (two plants each have a number 12)."""
    found = re.fullmatch(r"([A-Za-z]{1,10})-0*(\d{1,9})", number.strip())
    if found is None:
        return None
    pattern = f"^{found.group(1).upper()}-(.+-)?0*{found.group(2)}$"
    numbers: set[str] = set()
    for _, sql in KINDS:
        parts = re.match(r"select (\w+) from (\w+)", sql)
        if parts is None:
            continue
        column, table = parts.groups()
        numbers |= _set(db, f"select {column} from {table} where {column} ~ :p limit 2", p=pattern)  # noqa: S608
        if len(numbers) > 1:
            return None
    return next(iter(numbers)) if len(numbers) == 1 else None


def _set(db: Session, sql: str, **params: Any) -> set[str]:
    return {str(r[0]) for r in db.execute(text(sql), params) if r[0] is not None}


def _seeds(db: Session, kind: str, no: str) -> tuple[set[str], set[str]]:
    """The purchase requests and orders the document leads to directly."""
    if kind == "production_order":
        mrs = _set(db, "select no from material_request where order_no = :n", n=no)
        return _requests_of_mrs(db, mrs), set()
    if kind == "material_request":
        return _requests_of_mrs(db, {no}), set()
    if kind == "request":
        return {no}, set()
    if kind == "rfq":
        requests = _set(db, "select request_no from rfq_line where rfq_no = :n union select request_no from rfq where no = :n", n=no)  # fmt: skip
        return requests, _set(db, "select no from po where rfq_no = :n", n=no)
    if kind == "po":
        return set(), {no}
    if kind == "goods_receipt":
        return set(), _set(db, "select po_no from goods_receipt where no = :n", n=no)
    if kind == "service_entry":
        return set(), _set(db, "select po_no from service_entry where no = :n", n=no)
    if kind == "invoice":
        return set(), _pos_of_invoices(db, {no} | _set(db, "select ref_invoice_no from invoice where no = :n", n=no))
    payments = _payment_seeds(db, kind, no)
    invoices = _set(db, "select invoice_no from payment_allocation where payment_no = any(:p)", p=list(payments))
    return set(), _pos_of_invoices(db, invoices) | _set(
        db, "select po_no from payment where no = any(:p)", p=list(payments)
    )


def _payment_seeds(db: Session, kind: str, no: str) -> set[str]:
    if kind == "payment_run":
        return _set(db, "select no from payment where run_no = :n", n=no)
    return {no} if kind == "payment" else set()


def _requests_of_mrs(db: Session, mrs: set[str]) -> set[str]:
    return _set(
        db,
        "select b.request_no from material_request_buy b join material_request_line l on l.id = b.mr_line_id "
        "where l.mr_no = any(:m)",
        m=list(mrs),
    )


def _pos_of_invoices(db: Session, invoices: set[str]) -> set[str]:
    return _set(db, "select po_no from invoice_line where invoice_no = any(:i)", i=list(invoices))


def chain(db: Session, no: str) -> dict[str, Any] | None:
    """The chain the document is part of, stage by stage, or None when no document has this number."""
    no = no.strip()
    kind = kind_of(db, no)
    if kind is None:
        return None
    requests, pos = _seeds(db, kind, no)
    requests |= _set(db, "select request_no from po_line_source where po_no = any(:p) and status <> 'cancelled'", p=list(pos))  # fmt: skip
    pos |= _set(db, "select po_no from po_line_source where request_no = any(:r) and status <> 'cancelled'", r=list(requests))  # fmt: skip
    # one request's trace shows the lines and sources that carry that request, not its neighbours on a consolidated order
    focus = frozenset({no}) if kind == "request" else None
    who = People(db)
    mrs = _set(
        db,
        "select l.mr_no from material_request_buy b join material_request_line l on l.id = b.mr_line_id "
        "where b.request_no = any(:r)",
        r=list(requests),
    )
    if kind == "material_request":
        mrs.add(no)
    if kind == "production_order":
        mrs |= _set(db, "select no from material_request where order_no = :n", n=no)
    invoices = _set(db, "select invoice_no from invoice_line where po_no = any(:p)", p=list(pos))
    if kind == "invoice":
        invoices.add(no)
    payment_seeds = _payment_seeds(db, kind, no)
    invoices |= _set(db, "select invoice_no from payment_allocation where payment_no = any(:p)", p=list(payment_seeds))
    invoices |= _set(db, "select no from invoice where ref_invoice_no = any(:i)", i=list(invoices))
    items = {
        "production_order": _production_orders(db, mrs, no if kind == "production_order" else None),
        "material_request": _material_requests(db, mrs, who),
        "request": _requests(db, requests, who),
        "rfq": _rfqs(db, requests, pos, who, no if kind == "rfq" else None),
        "po": _orders(db, pos, who, focus),
        "goods_receipt": _receipts(db, pos, who),
        "inspection": _inspections(db, pos, who),
        "supplier_return": _returns(db, pos, who),
        "service_entry": _service_entries(db, pos, who),
        "invoice": _invoices(db, invoices, who),
        "payment": _payments(db, invoices, pos, who, payment_seeds),
    }
    runs = {r["run_no"] for r in items["payment"]}
    if kind == "payment_run":
        runs.add(no)
    run_rows = _rows(
        db,
        "select no, run_date, status, total, approved_by, proposed_by from payment_run where no = any(:r) order by no",
        r=list(runs),
    )
    shown = payment_runs.shown_status(db, {r["no"]: r["status"] for r in run_rows})
    items["payment_run"] = [
        _item(
            r["no"],
            r["run_date"],
            shown.get(r["no"], {}).get("status", r["status"]),
            amount=r["total"],
            who=who(r["approved_by"] or r["proposed_by"]),
            detail=shown.get(r["no"], {}).get("note", ""),
        )  # fmt: skip
        for r in run_rows
    ]
    return {
        "document": no,
        "kind": kind,
        "stages": [{"stage": k, "title": t, "items": items[k]} for k, t in STAGES if items[k]],
    }


def _rows(db: Session, sql: str, **params: Any) -> list[dict[str, Any]]:
    return [dict(r) for r in db.execute(text(sql), params).mappings()]


def _item(
    no: Any,
    date: Any,
    status: Any,
    *,
    qty: Any = None,
    amount: Any = None,
    who: Any = None,
    detail: str = "",
    sources: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    out = {"no": no, "date": date, "status": status, "qty": qty, "amount": amount, "who": who, "detail": detail}
    if sources:
        out["sources"] = sources  # the request lines a consolidated document serves (WP10)
    return out


def _sources(db: Session, pos: set[str]) -> list[dict[str, Any]]:
    """Every request line the orders' lines serve, with what each has received and been invoiced for."""
    return _rows(
        db,
        "select s.po_no, s.po_line_no, s.request_no, s.request_line_no, s.qty, s.received_qty, s.invoiced_qty, "
        "s.need_by, s.status, l.qty as line_qty from po_line_source s "
        "join po_line l on l.po_no = s.po_no and l.line_no = s.po_line_no where s.po_no = any(:p) "
        "order by s.po_no, s.po_line_no, s.need_by nulls last, s.request_no, s.request_line_no",
        p=list(pos),
    )


def _shown(rows: list[dict[str, Any]], focus: frozenset[str] | None) -> list[dict[str, Any]]:
    """The sources a trace shows: all of them, or only those of the request it starts from."""
    return [s for s in rows if focus is None or s["request_no"] in focus]


def _source_row(s: dict[str, Any]) -> dict[str, Any]:
    return {
        "request_no": s["request_no"], "line_no": s["request_line_no"], "po_line_no": s["po_line_no"],
        "qty": s["qty"], "line_qty": s["line_qty"], "received": s["received_qty"], "invoiced": s["invoiced_qty"],
        "need_by": s["need_by"], "status": s["status"],
    }  # fmt: skip


def _linked(db: Session, sql: str, **params: Any) -> dict[str, list[dict[str, Any]]]:
    """The request lines behind each document of one stage, by the document's number."""
    out: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in _rows(db, sql, **params):
        out[str(r["no"])].append({"request_no": r["request_no"], "line_no": r["request_line_no"]})
    return out


def _approvals(db: Session, table: str, column: str, nos: Iterable[str], who: People) -> dict[str, str]:
    out: dict[str, list[str]] = {}
    for r in _rows(
        db,
        f"select {column} as no, role, coalesce(acted_by, approver) as actor, status, acted_at from {table} "  # noqa: S608
        f"where {column} = any(:n) and status in ('approved', 'rejected', 'returned') order by acted_at nulls last, id",
        n=list(nos),
    ):
        when = f" {r['acted_at']:%d %b %Y}" if r["acted_at"] else ""
        out.setdefault(r["no"], []).append(f"{r['status']} by {who(r['actor'])} ({r['role']}){when}")
    return {k: "; ".join(v) for k, v in out.items()}


def _production_orders(db: Session, mrs: set[str], order_no: str | None) -> list[dict[str, Any]]:
    return [
        _item(
            r["order_no"], r["need_by"], r["status"], qty=r["qty"], detail=f"{r['product_code']}, needed by this date"
        )
        for r in _rows(
            db,
            "select distinct p.order_no, p.need_by, p.status, p.qty, p.product_code from production_order p "
            "where p.order_no = :o or p.id in (select production_order_id from material_request where no = any(:m)) "
            "order by p.order_no",
            o=order_no,
            m=list(mrs),
        )
    ]


def _material_requests(db: Session, mrs: set[str], who: People) -> list[dict[str, Any]]:
    return [
        _item(r["no"], r["created_at"], r["status"], qty=r["qty"], who=who(r["created_by"]),
              detail=f"for {r['order_no']}, {count(r['lines'], 'line')}")
        for r in _rows(
            db,
            "select m.no, m.created_at, m.status, m.created_by, m.order_no, count(l.id) as lines, "
            "case when count(l.id) = 1 then max(l.need_qty) end as qty "
            "from material_request m left join material_request_line l on l.mr_no = m.no where m.no = any(:m) "
            "group by m.no order by m.no",
            m=list(mrs),
        )
    ]  # fmt: skip


def _requests(db: Session, requests: set[str], who: People) -> list[dict[str, Any]]:
    approved = _approvals(db, "approval_step", "request_no", requests, who)
    return [
        {**_item(r["no"], r["created_at"], r["status"], qty=r["qty"], amount=r["total_value"],
                 who=who(r["requester"]) or ("System" if r["channel"] == "planning" else None),
                 detail=approved.get(r["no"], "")),
         "need_by": r["need_by"]}
        for r in _rows(
            db,
            "select r.no, r.created_at, r.status, r.total_value, r.channel, r.need_by, "
            "coalesce(nullif(btrim(r.requester), ''), nullif(btrim(r.owner_code), ''), "
            "(select nullif(v.made_by, '') from request_version v where v.request_no = r.no "
            " order by v.version limit 1), nullif(btrim(r.on_behalf_of), '')) as requester, "
            "case when count(l.line_no) = 1 then max(l.qty) end as qty from request r "
            "left join request_line l on l.request_no = r.no where r.no = any(:r) group by r.no order by r.no",
            r=list(requests),
        )
    ]  # fmt: skip


def _rfqs(db: Session, requests: set[str], pos: set[str], who: People, seed: str | None = None) -> list[dict[str, Any]]:
    out = []
    for r in _rows(
        db,
        "select q.no, coalesce(q.sent_at, q.created_at) as at, q.status, q.buyer, q.due_date, "
        "(select coalesce(array_agg(x), '{}') from (select request_no as x from rfq_line where rfq_no = q.no "
        " union select q.request_no) s where x is not null) as requests, "
        "(select count(*) from rfq_supplier s where s.rfq_no = q.no) as asked, "
        "(select count(distinct supplier_code) from quote where rfq_no = q.no) as quotes, "
        "(select case when count(*) = 1 then max(qty) end from rfq_line where rfq_no = q.no) as qty from rfq q where q.no in "
        "(select rfq_no from rfq_line where request_no = any(:r) union select rfq_no from po where no = any(:p)) "
        "or q.request_no = any(:r) or q.no = :seed order by q.no",
        r=list(requests),
        p=list(pos),
        seed=seed,
    ):
        awards = _rows(
            db,
            "select distinct supplier_code, by_user from award where rfq_no = :n and status in ('final', 'approved') "
            "order by supplier_code",
            n=r["no"],
        )
        won = f"; awarded to {', '.join(a['supplier_code'] for a in awards)}" if awards else ""
        out.append(
            {**_item(r["no"], r["at"], r["status"], qty=r["qty"], who=who(awards[0]["by_user"] if awards else r["buyer"]),
                     detail=f"{count(r['asked'], 'supplier')} asked, {r['quotes']} quoted{won}"),
             "requests": sorted(r["requests"]), "asked": r["asked"], "quotes": r["quotes"], "due": r["due_date"]}
        )  # fmt: skip
    return out


def _orders(db: Session, pos: set[str], who: People, focus: frozenset[str] | None = None) -> list[dict[str, Any]]:
    """Each order with what is still open on it, its closure state and its short-closes (R3.5, R2.7), and each request
    line its lines serve (one order line may serve several, WP10)."""
    from p2p.orders import closure  # noqa: PLC0415 - the closure check builds on the order tables

    approved = _approvals(db, "po_approval_step", "po_no", pos, who)
    by_order: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for s in _sources(db, pos):
        by_order[s["po_no"]].append(s)
    out = []
    for r in _rows(
        db,
        "select po.no, po.created_at, po.approved_at, po.status, po.total, po.buyer, po.version, po.touchless, "
        "po.rfq_no, po.contract_code, "
        "min(coalesce(l.promised_date, l.need_by)) filter (where l.status not in ('cancelled', 'closed', 'received')) as due, "
        "coalesce(s.trade_name, s.legal_name) as supplier, case when count(l.line_no) = 1 then max(l.qty) end as qty, "
        "count(distinct l.line_no) filter (where l.status <> 'cancelled') as deliveries, "
        "sum(case when l.status = 'cancelled' then 0 else greatest(l.qty - l.received_qty - l.short_closed_qty, 0) end) as to_receive, "
        "sum(greatest(l.received_qty - l.invoiced_qty, 0)) as to_invoice "
        "from po join supplier s on s.code = po.supplier_code join po_line l on l.po_no = po.no where po.no = any(:p) "
        "group by po.no, s.trade_name, s.legal_name order by po.no",
        p=list(pos),
    ):
        shown = _shown(by_order.get(r["no"], []), focus)
        live = [s for s in shown if s["status"] != "cancelled"]
        requests = len({s["request_no"] for s in live})
        deliveries = len({s["po_line_no"] for s in live}) if focus else int(r["deliveries"] or 0)
        parts = [
            f"{r['supplier']}, version {r['version']}, "
            f"{count(requests, 'request')}, {count(deliveries, 'delivery', 'deliveries')}",
            approved.get(r["no"], ""),
        ]
        parts.append("issued without a buyer (touchless)" if r["touchless"] else "")
        parts.append(f"{r['to_receive']:f} still to receive" if r["to_receive"] else "")
        parts.append(f"{r['to_invoice']:f} received, not invoiced" if r["to_invoice"] else "")
        state = closure.state(db, str(r["no"]))
        parts.append(
            f"Supply: complete ({state['supply_done_on'] or '-'}) | Money: "
            + ("settled" if not state["blockers"] else "; ".join(b["words"] for b in state["blockers"]))
        )
        out.append(
            {**_item(r["no"], r["approved_at"] or r["created_at"], r["status"], qty=r["qty"], amount=r["total"],
                     who=who(r["buyer"]), detail="; ".join(x for x in parts if x),
                     sources=[_source_row(s) for s in shown]),
             "to_receive": r["to_receive"], "to_invoice": r["to_invoice"], "closure": state,
             "supplier": r["supplier"], "rfq_no": r["rfq_no"], "contract": r["contract_code"], "due": r["due"]}
        )  # fmt: skip
    return out


def _receipts(db: Session, pos: set[str], who: People) -> list[dict[str, Any]]:
    serves = _linked(
        db,
        "select distinct g.no, s.request_no, s.request_line_no from goods_receipt g "
        "join gr_line l on l.gr_no = g.no "
        "join po_line_source s on s.po_no = l.po_no and s.po_line_no = l.po_line_no "
        "where g.po_no = any(:p) and s.status <> 'cancelled' order by g.no, s.request_no, s.request_line_no",
        p=list(pos),
    )
    return [
        {**_item(r["no"], r["accepted_on"] or r["gate_entry_at"], r["status"],
              qty=r["accepted"], amount=r["value"], who=who(r["received_by"]),
              detail=f"for {r['po_no']}"
              + (f"; {r['received']} received, {r['rejected']} rejected" if r["received"] is not None else "")
              + (f"; {r['refused']} refused at the dock" if r["refused"] else "")
              + (f"; reversed on {r['reversed_on']:%d %b %Y}: {r['reversal_reason']}" if r["reversed_on"] else ""),
              sources=serves.get(r["no"])),
         "po_no": r["po_no"], "accepted_total": r["accepted_total"], "inspection_status": r["inspection_status"]}
        for r in _rows(
            db,
            "select g.no, g.po_no, g.accepted_on, g.gate_entry_at, g.inspection_status, g.received_by, g.status, "
            "g.reversed_on, g.reversal_reason, case when count(*) = 1 then max(l.qty_received) end as received, "
            "case when count(*) = 1 then max(l.qty_accepted) end as accepted, "
            "sum(coalesce(l.qty_accepted, 0)) as accepted_total, "
            "case when count(*) = 1 then max(coalesce(l.qty_rejected, 0)) end as rejected, "
            "sum(coalesce(l.qty_refused, 0)) as refused, "
            "sum(round(coalesce(l.qty_accepted, 0) * pl.unit_price, 2)) as value from goods_receipt g "
            "join gr_line l on l.gr_no = g.no join po_line pl on pl.po_no = l.po_no and pl.line_no = l.po_line_no "
            "where g.po_no = any(:p) group by g.no order by g.gate_entry_at, g.no",
            p=list(pos),
        )
    ]  # fmt: skip


def _inspections(db: Session, pos: set[str], who: People) -> list[dict[str, Any]]:
    """What the inspection (or the gate check) of each receipt decided: accepted, rejected and why, under the receipt's
    own number."""
    out = []
    for r in _rows(
        db,
        "select g.no, g.po_no, g.inspection_status, g.inspected_by, g.inspected_at, g.accepted_on, "
        "sum(coalesce(l.qty_accepted, 0)) as accepted, sum(coalesce(l.qty_rejected, 0)) as rejected, "
        "string_agg(distinct l.reject_reason, '; ') as reasons from goods_receipt g join gr_line l on l.gr_no = g.no "
        "where g.po_no = any(:p) group by g.no "
        "having g.inspected_at is not null or sum(coalesce(l.qty_rejected, 0)) > 0 order by g.gate_entry_at, g.no",
        p=list(pos),
    ):
        said = f"for {r['po_no']}; {r['accepted']} accepted, {r['rejected']} rejected"
        out.append(
            {**_item(r["no"], r["inspected_at"] or r["accepted_on"], r["inspection_status"], qty=r["accepted"],
                  who=who(r["inspected_by"]), detail=said + (f": {r['reasons']}" if r["reasons"] else "")),
             "rejected": r["rejected"]}
        )  # fmt: skip
    return out


def _returns(db: Session, pos: set[str], who: People) -> list[dict[str, Any]]:
    """The goods sent back to the supplier on a return challan, with the supplier's outcome (replace or not)."""
    return [
        _item(
            r["no"],
            r["dispatched_on"] or r["created_at"],
            r["status"],
            qty=r["qty"],
            who=who(r["dispatched_by"] or r["created_by"]),
            detail=f"for {r['receipts']}; {r['reason']}"
            + (f"; outcome: {str(r['outcomes']).replace('_', ' ')}" if r["outcomes"] else ""),
        )
        for r in _rows(
            db,
            "select r.no, r.status, r.reason, r.dispatched_on, r.created_at, r.dispatched_by, r.created_by, "
            "sum(l.qty) as qty, string_agg(distinct l.gr_no, ', ') as receipts, string_agg(distinct l.outcome, ', ') as outcomes "
            "from supplier_return r join supplier_return_line l on l.return_no = r.no "
            "where l.po_no = any(:p) group by r.no order by r.created_at, r.no",
            p=list(pos),
        )
    ]


def _service_entries(db: Session, pos: set[str], who: People) -> list[dict[str, Any]]:
    serves = _linked(
        db,
        "select distinct e.no, s.request_no, s.request_line_no from service_entry e "
        "join po_line_source s on s.po_no = e.po_no and s.po_line_no = e.po_line_no "
        "where e.po_no = any(:p) and s.status <> 'cancelled' order by e.no, s.request_no, s.request_line_no",
        p=list(pos),
    )
    return [
        {**_item(r["no"], r["accepted_on"], r["status"] if r["status"] == "reversed" else "confirmed",
              qty=r["qty_accepted"], amount=r["amount_accepted"], who=who(r["accepted_by"]),
              detail=f"for {r['po_no']} line {r['po_line_no']}, by {r['via']}"
              + (f"; reversed on {r['reversed_on']:%d %b %Y}" if r["reversed_on"] else ""),
              sources=serves.get(r["no"])), "po_no": r["po_no"]}
        for r in _rows(
            db,
            "select no, po_no, po_line_no, accepted_on, qty_accepted, amount_accepted, accepted_by, via, status, "
            "reversed_on from service_entry where po_no = any(:p) order by accepted_on, no",
            p=list(pos),
        )
    ]  # fmt: skip


def _invoices(db: Session, invoices: set[str], who: People) -> list[dict[str, Any]]:
    serves = _linked(
        db,
        "select distinct i.no, s.request_no, s.request_line_no from invoice i "
        "join invoice_line l on l.invoice_no = i.no "
        "join po_line_source s on s.po_no = l.po_no and s.po_line_no = l.po_line_no "
        "where i.no = any(:i) and s.status <> 'cancelled' order by i.no, s.request_no, s.request_line_no",
        i=list(invoices),
    )
    out = []
    for r in _rows(
        db,
        "select i.no, i.type, i.supplier_invoice_no, i.invoice_date, i.status, i.total, i.entered_by, i.due_date, "
        "i.block_reason, (select case when count(*) = 1 then max(qty) end from invoice_line where invoice_no = i.no) as qty, "
        "(select coalesce(array_agg(distinct po_no), '{}') from invoice_line where invoice_no = i.no "
        " and po_no is not null) as orders, "
        "(select l.outcome from gstr2b_line l join gstr2b_import x on x.id = l.import_id "
        " where l.our_invoice_no = i.no and x.current order by l.id desc limit 1) as gstr2b "
        "from invoice i where i.no = any(:i) order by i.invoice_date, i.no",
        i=list(invoices),
    ):
        parts = [f"{r['type'].replace('_', ' ')} {r['supplier_invoice_no']}"]
        if r["due_date"]:
            parts.append(f"due {r['due_date']:%d %b %Y}")
        if r["block_reason"]:
            parts.append(str(r["block_reason"]))
        if r["gstr2b"]:
            parts.append(f"GSTR-2B: {str(r['gstr2b']).replace('_', ' ')}")
        out.append(
            {**_item(r["no"], r["invoice_date"], r["status"], qty=r["qty"], amount=r["total"], who=who(r["entered_by"]),
                     detail="; ".join(parts), sources=serves.get(r["no"])),
             "type": r["type"], "orders": r["orders"], "supplier_invoice_no": r["supplier_invoice_no"]}
        )  # fmt: skip
    return out


def _payments(db: Session, invoices: set[str], pos: set[str], who: People, seeds: set[str]) -> list[dict[str, Any]]:
    serves = _linked(
        db,
        "select distinct p.no, s.request_no, s.request_line_no from payment p "
        "left join payment_allocation pa on pa.payment_no = p.no "
        "left join invoice_line il on il.invoice_no = pa.invoice_no "
        "join po_line_source s on (s.po_no = il.po_no and s.po_line_no = il.po_line_no) "
        "or (s.po_no = p.po_no and p.po_no is not null) "
        "where (p.no in (select payment_no from payment_allocation where invoice_no = any(:i)) "
        "or p.po_no = any(:p)) and s.status <> 'cancelled' order by p.no, s.request_no, s.request_line_no",
        i=list(invoices),
        p=list(pos),
    )
    return [
        {**_item(r["no"], r["paid_on"] or r["run_date"], "paid" if r["status"] == "settled" else r["status"], amount=r["amount"],
              who=who(r["recorded_by"] or r["approved_by"] or r["proposed_by"]),
              detail="; ".join(x for x in (f"{r['type']} in {r['run_no']}", f"bank reference {r['utr']}" if r["utr"] else "") if x),
              sources=serves.get(r["no"])), "run_no": r["run_no"], "po_no": r["po_no"], "utr": r["utr"]}
        for r in _rows(
            db,
            "select p.no, p.type, p.run_no, p.amount, p.utr, p.paid_on, r.run_date, p.status, p.po_no, "
            "p.recorded_by, r.approved_by, r.proposed_by "
            "from payment p join payment_run r on r.no = p.run_no where p.no in "
            "(select payment_no from payment_allocation where invoice_no = any(:i)) or p.po_no = any(:p) "
            "or p.no = any(:seeds) order by p.no",
            i=list(invoices),
            p=list(pos),
            seeds=list(seeds),
        )
    ]  # fmt: skip
