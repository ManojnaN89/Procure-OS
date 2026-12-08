"""The Tracker tab: the documents of one buying case as a tree, purchase request, then its quotation requests, then the
orders. Built from the order trace (`trace.chain`); the goods receipt, invoice and payment are not nodes, they are
words on the order. No amounts are shown. A document the reader may not open is listed without a link."""

from collections import defaultdict
from typing import Any
from urllib.parse import quote

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.formulas.words import count
from p2p.invoices import trace
from p2p.platform import permissions
from p2p.platform.request_reads import MINE, RequestReader
from p2p.requests import progress

KINDS = ("request", "rfq", "po")
SHORT = {"request": "PR", "rfq": "RFQ", "po": "PO"}
PAGES = {"request": "requisitions", "rfq": "rfqs", "po": "purchase-orders"}
# a request's other statuses (sent, part received, closed ...) are worded as the list's and the header's badge words them
REQUEST_WORDS = {
    "draft": "Draft", "submitted": "Waiting for approval", "approved": "Approved", "returned": "Returned",
    "rejected": "Rejected", "cancelled": "Cancelled",
}  # fmt: skip
ORDER_WORDS = {
    "draft": "Draft", "submitted": "Waiting for approval", "pending": "Waiting for approval", "approved": "Approved",
    "sent": "Sent", "acknowledged": "Acknowledged", "part_received": "Part received", "received": "Goods received",
    "closed": "Closed", "cancelled": "Cancelled",
}  # fmt: skip
OPEN_ORDER = ("sent", "acknowledged", "part_received")  # the orders that still have a delivery date to wait for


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


def request_words(status: str) -> str:
    return REQUEST_WORDS.get(status) or status.replace("_", " ").capitalize()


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


class DocumentTree:
    """The tree of the case one document belongs to. An order or quotation request starts at its purchase request(s);
    an order that serves several requests is under each of them."""

    def __init__(self, db: Session, access: PageAccess, kind: str, no: str) -> None:
        raw = trace.chain(db, no) or {"stages": []}
        stages = {s["stage"]: {str(i["no"]): i for i in s["items"]} for s in raw["stages"]}
        self.access, self.kind, self.no = access, kind, no
        self.requests, self.rfqs, self.orders = (stages.get(k, {}) for k in KINDS)
        self.titles = request_titles(db, list(self.requests))
        self.request_status = self._request_status(db)
        self.bills: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for bill in stages.get("invoice", {}).values():
            for po_no in bill["orders"]:
                self.bills[po_no].append(bill)

    def _request_status(self, db: Session) -> dict[str, str]:
        """Each request's status as the list and the header word it (`progress.shown_status`)."""
        nos = [no for no, doc in self.requests.items() if doc["status"] in ("approved", "closed")]
        lines, ordered = progress.by_request(db, nos), progress.ordered_requests(db, nos)
        return {
            no: progress.shown_status(
                doc["status"],
                progress.summarize(part for parts in lines.get(no, {}).values() for part in parts),
                ordered_line=no in ordered,
            )
            for no, doc in self.requests.items()
        }

    def build(self) -> dict[str, Any]:
        roots = [self._request(no) for no in self._root_requests()]
        if not roots:  # raised by hand: no purchase request above it
            roots = [self._order(self.orders[self.no]) if self.kind == "po" else self._rfq(self.rfqs[self.no], [])]
        return {"document": self.no, "kind": self.kind, "summary": self._summary(roots), "roots": roots}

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
        return self._node("request", doc, self.titles.get(no, ""), request_words(self.request_status[no]),
                          ("needed by", doc["need_by"]) if open_ else None, under + [self._order(o) for o in direct])  # fmt: skip

    def _rfq(self, doc: dict[str, Any], orders: list[dict[str, Any]]) -> dict[str, Any]:
        due = ("closes", doc["due"]) if doc["status"] == "sent" else None
        return self._node("rfq", doc, "", rfq_words(doc), due, [self._order(o) for o in orders])

    def _order(self, doc: dict[str, Any]) -> dict[str, Any]:
        words = [ORDER_WORDS.get(doc["status"], doc["status"]), invoice_words(self.bills[str(doc["no"])])]
        label = doc["supplier"] + (" (contract)" if doc["contract"] else "")
        due = ("due", doc["due"]) if doc["status"] in OPEN_ORDER else None
        return self._node("po", doc, label, " · ".join(w for w in words if w), due, [])

    def _node(self, kind: str, doc: dict[str, Any], label: str, status: str, next_: tuple[str, Any] | None,
              children: list[dict[str, Any]]) -> dict[str, Any]:  # fmt: skip
        no = str(doc["no"])
        return {
            "kind": kind, "no": no, "label": label, "status": status, "children": children,
            "next": {"label": next_[0], "date": next_[1].isoformat()} if next_ and next_[1] else None,
            "current": no == self.no,
            "href": f"#/{PAGES[kind]}/{quote(no, safe='')}" if self.access.can_open(kind, no) else None,
        }  # fmt: skip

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
