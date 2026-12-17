"""The Tracker tab: the documents of one buying case as a tree, purchase request, then its quotation requests, then the
orders, and the whole chain as steps (requisition, approval, RFQ, purchase orders, receipts, invoices, payment).
Built from the order trace (`trace.chain`) and the request approval steps (`workflow.steps_of`); read only. The tree
nodes carry no amounts. In the steps, an invoice or payment amount is shown only to a reader who may read that
amount (the order's amount counts: its invoice and payment are the same money); a reader who may only open their
own request sees the documents without amounts. A document the reader may not open is listed without a link."""

from collections import defaultdict
from decimal import Decimal
from typing import Any
from urllib.parse import quote

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.approvals.rules import band_label
from p2p.approvals.workflow import steps_of
from p2p.formulas.money import format_qty, round_money
from p2p.formulas.words import count
from p2p.invoices import trace, track
from p2p.platform import permissions
from p2p.platform.request_reads import MINE, RequestReader
from p2p.platform.rows import rows
from p2p.requests import progress

KINDS = ("request", "rfq", "po")
SHORT = {"request": "PR", "rfq": "RFQ", "po": "PO"}
PAGES = {"request": "requisitions", "rfq": "rfqs", "po": "purchase-orders"}
ORDER_WORDS = {
    "draft": "Draft", "submitted": "Waiting for approval", "pending": "Waiting for approval", "approved": "Approved",
    "sent": "Sent", "acknowledged": "Acknowledged", "part_received": "Part received", "received": "Goods received",
    "closed": "Closed", "cancelled": "Cancelled",
}  # fmt: skip
OPEN_ORDER = ("sent", "acknowledged", "part_received")  # the orders that still have a delivery date to wait for
# The whole chain as the Tracker tab groups it, in order; keys are the trace stage names, labels the owner's words.
STEPS = (
    ("request", "Requisition"), ("approval", "Approval"), ("rfq", "RFQ"), ("po", "Purchase orders"),
    ("goods_receipt", "Receipts"), ("invoice", "Invoices"), ("payment", "Payment"),
)  # fmt: skip
APPROVAL_WORDS = {
    "approved": "Approved", "pending": "Waiting for approval", "waiting": "Waiting", "rejected": "Rejected",
    "returned": "Sent back", "cancelled": "Cancelled",
}  # fmt: skip
RECEIPT_WORDS = {"posted": "Posted", "reversed": "Reversed", "cancelled": "Cancelled", "confirmed": "Confirmed"}
INVOICE_WORDS = {
    "received": "Received", "matched": "Matched", "blocked": "On hold", "awaiting_authorisation": "Waiting for authorisation",
    "awaiting_approval": "Waiting for approval", "approved": "Approved for payment", "part_paid": "Part paid",
    "paid": "Paid", "cancelled": "Cancelled", "payment_issue": "Payment issue",
}  # fmt: skip
PAYMENT_WORDS = {
    "proposed": "Waiting for approval", "approved": "Approved", "file_generated": "Bank file made", "paid": "Paid",
    "cancelled": "Cancelled", "planned": "Planned", "ready_for_file": "Awaiting bank file", "in_file": "In the bank file",
    "recorded": "Recorded, waiting for the bank", "settled": "Paid", "failed": "Returned by the bank",
    "reversed": "Reversed", "rejected": "Rejected", "part_paid": "Part paid", "returned": "Payment returned",
}  # fmt: skip


class PageAccess:
    """Who may open the page of a document, by the rule the page's own route uses: the tree names every document of
    the case to whoever may open the one they are on, and links the ones they may open."""

    def __init__(self, db: Session, user_id: int) -> None:
        self.db, self.user_id = db, user_id
        self.requests = RequestReader(db, user_id)

    def can_open(self, kind: str, no: str) -> bool:
        if kind == "rfq":
            return permissions.can_any(self.db, self.user_id, *permissions.SCREENS["quotations"])
        if kind == "po":
            return permissions.can_any(self.db, self.user_id, *permissions.ORDER_PAGE)
        if kind == "goods_receipt":
            return permissions.can_any(self.db, self.user_id, *permissions.SCREENS["receiving"])
        if kind == "service_entry":
            return permissions.can_any(self.db, self.user_id, *permissions.SCREENS["receiving"], "request.view_own")
        if kind == "invoice":
            return permissions.can_any(self.db, self.user_id, *permissions.SCREENS["invoices"])
        if kind in ("payment", "payment_run"):
            return permissions.can_any(self.db, self.user_id, *permissions.SCREENS["payments"])
        if not permissions.can_any(self.db, self.user_id, *permissions.SCREENS["requests"]):
            return False
        row = self.db.execute(
            text(f"select r.ship_to_location, r.department_code, {MINE} as mine from request r where r.no = :n"),  # noqa: S608
            {"n": no, "me": self.requests.me},
        ).mappings().first()  # fmt: skip
        return bool(row and self.requests.allows(dict(row)))


def request_titles(db: Session, nos: list[str]) -> dict[str, str]:
    """'Pump shaft and 3 more' for each request: its first item and how many others it has."""
    names: dict[str, list[str]] = defaultdict(list)
    for no, name in db.execute(
        text(
            "select l.request_no, coalesce(i.name, l.free_text, l.item_code) from request_line l "
            "left join item i on i.code = l.item_code where l.request_no = any(:n) order by l.request_no, l.line_no"
        ),
        {"n": nos},
    ):
        names[str(no)].append(str(name or "Item"))
    return {no: f"{n[0]} and {len(n) - 1} more" if len(n) > 1 else n[0] for no, n in names.items()}


def invoice_words(invoices: list[dict[str, Any]]) -> str:
    """Where the supplier's invoices on one order stand: Paid, Part paid, Invoiced, or nothing yet."""
    bills = [i for i in invoices if i["type"] == "invoice" and i["status"] != "cancelled"]
    if not bills:
        return ""
    if all(i["status"] == "paid" for i in bills):
        return "Paid"
    return "Part paid" if any(i["status"] in ("paid", "part_paid") for i in bills) else "Invoiced"


def rfq_words(rfq: dict[str, Any]) -> str:
    if rfq["status"] == "sent":
        return (
            f"Waiting for quotes ({rfq['quotes']} of {rfq['asked']})" if rfq["quotes"] < rfq["asked"] else "Quotes in"
        )
    return {"award_proposed": "Award waiting for approval"}.get(rfq["status"], str(rfq["status"]).capitalize())


def _iso(value: Any) -> str | None:
    return value.isoformat() if hasattr(value, "isoformat") else (str(value) if value is not None else None)


def _words(words: dict[str, str], status: Any) -> str:
    code = str(status or "")
    return words.get(code, code.replace("_", " ").capitalize())


class DocumentTree:
    """The tree of the case one document belongs to. An order or quotation request starts at its purchase request(s);
    an order that serves several requests is under each of them."""

    def __init__(self, db: Session, access: PageAccess, kind: str, no: str) -> None:
        raw = trace.chain(db, no) or {"stages": []}
        stages = {s["stage"]: {str(i["no"]): i for i in s["items"]} for s in raw["stages"]}
        self.db, self.access, self.kind, self.no = db, access, kind, no
        self.stages = stages
        self.requests, self.rfqs, self.orders = (stages.get(k, {}) for k in KINDS)
        self.titles = request_titles(db, list(self.requests))
        self.request_status = self._request_status(db)
        self.bills: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for bill in stages.get("invoice", {}).values():
            for po_no in bill["orders"]:
                self.bills[po_no].append(bill)
        self.reader = track.Reader(db, access.user_id)
        self.people = trace.People(db)
        self._bands: dict[tuple[str, int | None], str | None] = {}
        self.heads = (
            {
                str(r["no"]): r
                for r in rows(
                    db,
                    "select no, status, decision_reason, decided_at, rule_code, rule_version from request "
                    "where no = any(:nos)",
                    nos=list(self.requests),
                )
            }
            if self.requests
            else {}
        )

    def _request_status(self, db: Session) -> dict[str, str]:
        """Each request's status in the words the list and the header use (`progress.status_word`)."""
        nos = [no for no, doc in self.requests.items() if doc["status"] in ("approved", "closed")]
        lines, ordered = progress.by_request(db, nos), progress.ordered_requests(db, nos)
        bought = progress.being_bought(db, nos)
        return {
            no: progress.status_word(
                progress.shown_status(
                    doc["status"],
                    progress.summarize(part for parts in lines.get(no, {}).values() for part in parts),
                    ordered_line=no in ordered,
                ),
                being_bought=no in bought,
            )
            for no, doc in self.requests.items()
        }

    def build(self) -> dict[str, Any]:
        roots = [self._request(no) for no in self._root_requests()]
        if not roots:  # raised by hand: no purchase request above it
            roots = [self._order(self.orders[self.no]) if self.kind == "po" else self._rfq(self.rfqs[self.no], [])]
        return {
            "document": self.no, "kind": self.kind, "summary": self._summary(roots), "roots": roots,
            "steps": self._steps(),
        }  # fmt: skip

    def _root_requests(self) -> list[str]:
        if self.kind == "request":
            return [self.no]
        found = self.rfqs[self.no]["requests"] if self.kind == "rfq" else self._serves(self.orders[self.no])
        return sorted(no for no in found if no in self.requests)

    @staticmethod
    def _serves(order: dict[str, Any]) -> set[str]:
        return {str(s["request_no"]) for s in order.get("sources") or [] if s["status"] != "cancelled"}

    @staticmethod
    def _by_date(docs: Any) -> list[dict[str, Any]]:
        return sorted(docs, key=lambda d: (str(d["date"] or ""), str(d["no"])))

    def _for(self, order: dict[str, Any], request_no: str) -> bool:
        served = self._serves(order)
        return request_no in served or not served

    def _request(self, no: str) -> dict[str, Any]:
        asked = [q for q in self._by_date(self.rfqs.values()) if no in q["requests"]]
        orders = self._by_date(o for o in self.orders.values() if self._for(o, no))
        under = [self._rfq(q, [o for o in orders if o["rfq_no"] == q["no"]]) for q in asked]
        direct = [o for o in orders if o["rfq_no"] not in {q["no"] for q in asked}]
        doc = self.requests[no]
        open_ = doc["status"] in ("draft", "submitted", "approved")
        return self._node("request", doc, self.titles.get(no, ""), self.request_status[no],
                          ("needed by", doc["need_by"]) if open_ else None, under + [self._order(o) for o in direct])  # fmt: skip

    def _rfq(self, doc: dict[str, Any], orders: list[dict[str, Any]]) -> dict[str, Any]:
        due = ("closes", doc["due"]) if doc["status"] == "sent" else None
        return self._node("rfq", doc, "", rfq_words(doc), due, [self._order(o) for o in orders])

    def _order_status_words(self, doc: dict[str, Any]) -> str:
        words = [ORDER_WORDS.get(doc["status"], doc["status"]), invoice_words(self.bills[str(doc["no"])])]
        return " · ".join(w for w in words if w)

    def _order(self, doc: dict[str, Any]) -> dict[str, Any]:
        label = doc["supplier"] + (" (contract)" if doc["contract"] else "")
        due = ("due", doc["due"]) if doc["status"] in OPEN_ORDER else None
        return self._node("po", doc, label, self._order_status_words(doc), due, [])

    def _node(self, kind: str, doc: dict[str, Any], label: str, status: str, next_: tuple[str, Any] | None,
              children: list[dict[str, Any]]) -> dict[str, Any]:  # fmt: skip
        no = str(doc["no"])
        return {
            "kind": kind, "no": no, "label": label, "status": status, "children": children,
            "next": {"label": next_[0], "date": next_[1].isoformat()} if next_ and next_[1] else None,
            "current": no == self.no,
            "href": f"#/{PAGES[kind]}/{quote(no, safe='')}" if self.access.can_open(kind, no) else None,
        }  # fmt: skip

    # ---- the whole chain as steps ---------------------------------------------------------------------

    def _steps(self) -> list[dict[str, Any]]:
        """Requisition, approval, RFQ, orders, receipts, invoices, payment: every step in chain order, even when a
        step has no documents yet, so whoever draws it groups by `key` without reordering."""
        grouped = {
            "request": self._request_documents(), "approval": self._approval_documents(),
            "rfq": self._rfq_documents(), "po": self._po_documents(),
            "goods_receipt": self._receipt_documents(), "invoice": self._invoice_documents(),
            "payment": self._payment_documents(),
        }  # fmt: skip
        return [{"key": key, "label": label, "documents": grouped[key]} for key, label in STEPS]

    def _document(
        self, kind: str, doc: dict[str, Any], status: str, label: str = "", href: str | None = None, **extra: Any
    ) -> dict[str, Any]:
        no = str(doc["no"])
        return {
            "kind": kind, "no": no, "number": no, "date": _iso(doc.get("date")), "status": status,
            "status_code": str(doc.get("status") or ""), "label": label, "href": href, **extra,
        }  # fmt: skip

    def _href(self, kind: str, no: str, page: str) -> str | None:
        return f"#/{page}/{quote(no, safe='')}" if self.access.can_open(kind, no) else None

    def _request_documents(self) -> list[dict[str, Any]]:
        return [
            self._document(
                "request",
                doc,
                self.request_status[no],
                self.titles.get(no, ""),
                self._href("request", no, PAGES["request"]),
            )
            for doc in self._by_date(self.requests.values())
            for no in [str(doc["no"])]
        ]

    def _rfq_documents(self) -> list[dict[str, Any]]:
        return [
            self._document(
                "rfq",
                doc,
                rfq_words(doc),
                "",
                self._href("rfq", str(doc["no"]), PAGES["rfq"]),
                asked=doc.get("asked"),
                quotes=doc.get("quotes"),
            )
            for doc in self._by_date(self.rfqs.values())
        ]

    def _po_documents(self) -> list[dict[str, Any]]:
        out = []
        for doc in self._by_date(self.orders.values()):
            no = str(doc["no"])
            label = doc["supplier"] + (" (contract)" if doc["contract"] else "")
            out.append(
                self._document(
                    "po",
                    doc,
                    self._order_status_words(doc),
                    label,
                    self._href("po", no, PAGES["po"]),
                    supplier=doc.get("supplier"),
                    contract=doc.get("contract"),
                    rfq_no=doc.get("rfq_no"),
                )
            )
        return out

    def _rule_label(self, code: Any, version: Any) -> str | None:
        if not code:
            return None
        key = (str(code), int(version) if version is not None else None)
        if key not in self._bands:
            band = band_label(self.db, "request", key[0], key[1])
            self._bands[key] = (
                f"{key[0]} v{key[1]} ({band})"
                if band and key[1] is not None
                else (f"{key[0]} v{key[1]}" if key[1] is not None else key[0])
            )
        return self._bands[key]

    def _approval_documents(self) -> list[dict[str, Any]]:
        """Each request step of the latest approval round (`workflow.steps_of`): who approved, or is to approve, when
        and under which rule. A request with no step says why in its stored decision: a system-made request needed
        no approval, a person's within the automatic limit approved itself, a draft has not been submitted."""
        out: list[dict[str, Any]] = []
        for doc in self._by_date(self.requests.values()):
            no = str(doc["no"])
            head = self.heads.get(no, {})
            href = self._href("request", no, PAGES["request"])
            steps = steps_of(self.db, no)
            if steps:
                for step in steps:
                    who = (
                        self.people(step.get("acted_by"))
                        if step.get("acted_by")
                        else step.get("delegate_name") or step.get("approver_name") or self.people(step.get("approver"))
                    )
                    out.append(
                        {
                            "kind": "approval",
                            "no": no,
                            "number": no,
                            "date": _iso(step.get("acted_at")),
                            "status": _words(APPROVAL_WORDS, step.get("status")),
                            "status_code": str(step.get("status") or ""),
                            "label": "",
                            "href": href,
                            "request_no": no,
                            "who": who,
                            "role": step.get("role"),
                            "approver": self.people(step.get("approver")),
                            "step": step.get("step"),
                            "rule_code": step.get("rule_code") or head.get("rule_code"),
                            "rule_version": step.get("rule_version")
                            if step.get("rule_version") is not None
                            else head.get("rule_version"),
                            "rule_label": self._rule_label(
                                step.get("rule_code") or head.get("rule_code"),
                                step.get("rule_version")
                                if step.get("rule_version") is not None
                                else head.get("rule_version"),
                            ),
                            "route_reason": step.get("route_reason") or "",
                            "comment": step.get("comment") or "",
                        }
                    )
                continue
            reason = str(head.get("decision_reason") or "").strip()
            first = reason.split(". ")[0].rstrip(".") if reason else ""
            if first.startswith("No approval needed: made by the system"):
                status, who = first, "System"
            elif first.startswith(("Auto-approved", "Autopilot policy")):
                status, who = "Approved automatically", "System"
            elif not reason:
                status = "Not submitted" if head.get("status") == "draft" else _words({}, head.get("status"))
                who = None
            else:
                status, who = first, None
            out.append(
                {
                    "kind": "approval",
                    "no": no,
                    "number": no,
                    "date": _iso(head.get("decided_at")),
                    "status": status,
                    "status_code": str(head.get("status") or ""),
                    "label": "",
                    "href": href,
                    "request_no": no,
                    "who": who,
                    "role": None,
                    "approver": None,
                    "step": None,
                    "rule_code": head.get("rule_code"),
                    "rule_version": head.get("rule_version"),
                    "rule_label": self._rule_label(head.get("rule_code"), head.get("rule_version")),
                    "route_reason": "",
                    "comment": "",
                    "detail": reason,
                }
            )
        return out

    def _receipt_documents(self) -> list[dict[str, Any]]:
        raw: list[tuple[str, dict[str, Any]]] = [
            ("goods_receipt", doc) for doc in self.stages.get("goods_receipt", {}).values()
        ] + [("service_entry", doc) for doc in self.stages.get("service_entry", {}).values()]
        out = []
        for kind, doc in sorted(raw, key=lambda pair: (str(pair[1].get("date") or ""), str(pair[1]["no"]))):
            qty = doc.get("qty") if doc.get("qty") is not None else doc.get("accepted_total")
            quantity = format_qty(Decimal(str(qty))) if qty is not None else None
            page = "receiving" if kind == "goods_receipt" else "services?tab=done&entry="
            href = (
                self._href(kind, str(doc["no"]), page)
                if kind == "goods_receipt"
                else (
                    f"#/services?tab=done&entry={quote(str(doc['no']), safe='')}"
                    if self.access.can_open(kind, str(doc["no"]))
                    else None
                )
            )
            out.append(
                self._document(
                    kind,
                    doc,
                    _words(RECEIPT_WORDS, doc.get("status")),
                    "",
                    href,
                    qty=quantity,
                    quantity_accepted=quantity,
                    accepted_qty=quantity,
                    po_no=doc.get("po_no"),
                    who=doc.get("who"),
                )
            )
        return out

    def _amount_visible(self, kind: str, no: str) -> bool:
        """Whether this reader may see the amount of an invoice or payment: their own right to it, or to the amount
        of the order it pays for (a buyer sees the order total, and the invoice and payment are that same money)."""
        if self.reader.can_read_amount(kind, no):
            return True
        return any(
            self.reader.can_read_amount("po", str(po_no)) for po_no in self.reader.orders(kind, no) if po_no is not None
        )

    def _amount(self, kind: str, no: str, amount: Any) -> tuple[str | None, bool]:
        if amount is None:
            return None, False
        if self._amount_visible(kind, no):
            return str(round_money(Decimal(str(amount)))), False
        return None, True

    def _invoice_documents(self) -> list[dict[str, Any]]:
        out = []
        for doc in self._by_date(self.stages.get("invoice", {}).values()):
            no = str(doc["no"])
            amount, restricted = self._amount("invoice", no, doc.get("amount"))
            orders = [str(po_no) for po_no in doc.get("orders") or []]
            out.append(
                self._document(
                    "invoice",
                    doc,
                    _words(INVOICE_WORDS, doc.get("status")),
                    "",
                    self._href("invoice", no, "invoices"),
                    amount=amount,
                    amount_restricted=restricted,
                    orders=orders,
                    po_no=orders[0] if orders else None,
                    supplier_invoice_no=doc.get("supplier_invoice_no"),
                    type=doc.get("type"),
                    who=doc.get("who"),
                )
            )
        return out

    def _payment_documents(self) -> list[dict[str, Any]]:
        payments = self.stages.get("payment", {})
        if payments:
            out = []
            for doc in self._by_date(payments.values()):
                no = str(doc["no"])
                amount, restricted = self._amount("payment", no, doc.get("amount"))
                run_no = str(doc["run_no"]) if doc.get("run_no") else None
                href = (
                    f"#/payments/runs/{quote(run_no, safe='')}"
                    if run_no and self.access.can_open("payment", no)
                    else None
                )
                out.append(
                    self._document(
                        "payment",
                        doc,
                        _words(PAYMENT_WORDS, doc.get("status")),
                        "",
                        href,
                        amount=amount,
                        amount_restricted=restricted,
                        run_no=run_no,
                        payment_run=run_no,
                        payment_reference=doc.get("utr") or run_no,
                        utr=doc.get("utr"),
                        po_no=doc.get("po_no"),
                        who=doc.get("who"),
                    )
                )
            return out
        out = []
        for doc in self._by_date(self.stages.get("payment_run", {}).values()):
            no = str(doc["no"])
            amount, restricted = self._amount("payment_run", no, doc.get("amount"))
            out.append(
                self._document(
                    "payment_run",
                    doc,
                    _words(PAYMENT_WORDS, doc.get("status")),
                    "",
                    self._href("payment_run", no, "payments/runs"),
                    amount=amount,
                    amount_restricted=restricted,
                    run_no=no,
                    payment_run=no,
                    payment_reference=no,
                    who=doc.get("who"),
                )
            )
        return out

    def _summary(self, roots: list[dict[str, Any]]) -> str:
        """'1 PR → 2 RFQs → 3 POs · 1 received · 1 paid': each document counted once, however many times it shows."""
        seen: dict[str, set[str]] = {k: set() for k in KINDS}
        todo = list(roots)
        while todo:
            node = todo.pop()
            seen[node["kind"]].add(node["no"])
            todo.extend(node["children"])
        parts = [count(len(seen[k]), SHORT[k]) for k in KINDS if seen[k]]
        received = sum(self.orders[no]["status"] in ("received", "closed") for no in seen["po"])
        paid = sum(invoice_words(self.bills[no]) == "Paid" for no in seen["po"])
        tail = [f"{n} {word}" for n, word in ((received, "received"), (paid, "paid")) if n]
        return " → ".join(parts) + "".join(f" · {t}" for t in tail)
