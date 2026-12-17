"""Permission-aware projection of the document trace."""

from collections import defaultdict
from functools import cached_property
from typing import Any
from urllib.parse import quote

from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.approvals.workflow import org_code_of
from p2p.invoices import trace
from p2p.platform import permissions
from p2p.platform.rows import rows
from p2p.receiving.kinds import IS_SERVICE, SERVICE_JOINS
from p2p.requests.combining import PERSONAL_SHORTFALL

# an invoice is checked against what was received, so the people who work on invoices see the delivery (and never enter one)
INVOICE_DESK = ("invoice.view", "invoice.book", "invoice.match")
DELIVERED = (*permissions.RECEIVING, *INVOICE_DESK)
_READS = {
    "production_order": ("mrp.run", "mrp.release", "demand.import", "material.manage"),
    "material_request": ("material.manage", "mrp.run", "mrp.release"),
    "request": ("request.view",),
    "rfq": permissions.QUOTATIONS,
    "po": tuple(action for action in permissions.ORDERS if action != "po.approve"),
    "goods_receipt": DELIVERED,
    "inspection": DELIVERED,
    "supplier_return": DELIVERED,
    "service_entry": ("grn.create", *INVOICE_DESK),
    "invoice": permissions.INVOICES,
    "payment": permissions.PAYMENTS,
    "payment_run": permissions.PAYMENTS,
}
_ORDER_SCOPES = """
    select distinct p.ship_to_location, r.department_code from po p
    left join po_request pr on pr.po_no = p.no left join request r on r.no = pr.request_no
    where p.no = any(:nos)
"""
_SCOPES = {
    "production_order": "select location_code, null from production_order where order_no = :no",
    "material_request": "select location_code, department_code from material_request where no = :no",
    "request": "select ship_to_location, department_code from request where no = :no",
    "rfq": """
        select distinct coalesce(q.delivery_location, r.ship_to_location), r.department_code
        from rfq q left join rfq_line l on l.rfq_no = q.no
        left join request r on r.no = coalesce(l.request_no, q.request_no) where q.no = :no
    """,
}
_ORDER_LINKS = {
    "goods_receipt": "select po_no from goods_receipt where no = :no",
    "inspection": "select po_no from goods_receipt where no = :no",
    "supplier_return": "select distinct po_no from supplier_return_line where return_no = :no and po_no is not null",
    "service_entry": "select po_no from service_entry where no = :no",
    "invoice": "select distinct po_no from invoice_line where invoice_no = :no",
    "payment": """
        select po_no from payment where no = :no and po_no is not null union
        select l.po_no from payment_allocation a left join invoice_line l on l.invoice_no = a.invoice_no
        where a.payment_no = :no
    """,
    "payment_run": """
        select p.po_no from payment p where p.run_no = :no and p.po_no is not null union
        select l.po_no from payment p join payment_allocation a on a.payment_no = p.no
        left join invoice_line l on l.invoice_no = a.invoice_no where p.run_no = :no
        union select null from payment p where p.run_no = :no and p.po_no is null
          and not exists (select 1 from payment_allocation a where a.payment_no = p.no)
    """,
}
_FINANCIAL = ("po.create", "po.send", "invoice.view", "payment.view", "audit.view")


def document_key(db: Session, number: str) -> tuple[str, str] | None:
    number = number.strip()
    for candidate in dict.fromkeys((number, number.upper())):
        if candidate and (kind := trace.kind_of(db, candidate)):
            return kind, candidate
    if (full := trace.expand_number(db, number)) and (kind := trace.kind_of(db, full)):
        return kind, full  # a short number ('PO-12') when only one document can be meant
    return None


def open_document(db: Session, user_id: int, no: str) -> tuple["Reader", str, str]:
    found = document_key(db, no)
    if found is None:
        raise HTTPException(404, "Document not found")
    kind, number = found
    reader = Reader(db, user_id)
    if not reader.can_read(kind, number):
        raise HTTPException(404, "Document not found")
    return reader, kind, number


class Reader:
    def __init__(self, db: Session, user_id: int) -> None:
        self.db = db
        self.user_id = user_id
        self._scopes: dict[tuple[str, str], list[tuple[str | None, str | None]]] = {}
        self._orders: dict[tuple[str, str], set[str | None]] = {}
        self._decisions: dict[str, bool] = {}

    @cached_property
    def grants(self) -> dict[str, list[tuple[str | None, str | None]]]:
        result: dict[str, list[tuple[str | None, str | None]]] = defaultdict(list)
        for action, location, department in self.db.execute(
            text("""
                select p.action, r.scope_location, r.scope_department
                from user_role r join role_permission p on p.role = r.role where r.user_id = :id
            """),
            {"id": self.user_id},
        ):
            result[action].append((location, department))
        return result

    @cached_property
    def person(self) -> str | None:
        return org_code_of(self.db, self.user_id)

    def orders(self, kind: str, no: str) -> set[str | None]:
        key = kind, no
        if key not in self._orders:
            if kind == "po":
                self._orders[key] = {no}
            elif kind in _ORDER_LINKS:
                self._orders[key] = set(self.db.execute(text(_ORDER_LINKS[kind]), {"no": no}).scalars())
            else:
                self._orders[key] = set()
        return self._orders[key]

    def scopes(self, kind: str, no: str) -> list[tuple[str | None, str | None]]:
        key = kind, no
        if key not in self._scopes:
            if kind in _SCOPES:
                values = self.db.execute(text(_SCOPES[kind]), {"no": no})
            else:
                numbers = sorted(order for order in self.orders(kind, no) if order is not None)
                values = self.db.execute(text(_ORDER_SCOPES), {"nos": numbers})
            scopes = [(loc, dep) for loc, dep in values]
            if kind == "goods_receipt":
                receipt_location = self.db.execute(
                    text("select location_code from goods_receipt where no = :n"), {"n": no}
                ).scalar()
                scopes = [(receipt_location, dep) for _, dep in scopes] or [(receipt_location, None)]
            if kind in {"invoice", "payment", "payment_run"} and None in self.orders(kind, no):
                scopes.append((None, None))
            self._scopes[key] = scopes or [(None, None)]
        return self._scopes[key]

    def has(self, kind: str, no: str, *actions: str) -> bool:
        grants = [scope for action in actions for scope in self.grants.get(action, ())]
        if (None, None) in grants:
            return True
        return bool(grants) and all(
            any((a is None or a == loc) and (b is None or b == dep) for a, b in grants)
            for loc, dep in self.scopes(kind, no)
        )

    def _request(self, no: str) -> bool:
        if self._stores_request(no):
            return True
        if (
            self.has("request", no, "material.manage", "replenishment.run")
            and self.db.execute(
                text("""
                select 1 from recommendation where kind = 'reorder_point' and status = 'accepted'
                  and decision_note = :no and engine_figures->>'owner_id' = :uid limit 1
            """),
                {"no": no, "uid": str(self.user_id)},
            ).scalar()
        ):
            return True
        if not self.person:
            return False
        if (
            self.has("request", no, "request.view_own")
            and self.db.execute(
                text(
                    "select 1 from request r where r.no = :n and "  # noqa: S608 - fixed ownership predicate
                    f"(coalesce(r.requester, r.owner_code) = :me or ({PERSONAL_SHORTFALL}))"
                ),
                {"n": no, "me": self.person},
            ).scalar()
        ):
            return True
        return (
            self.has("request", no, "decision_records.view")
            and self.has("request", no, "request.approve")
            and bool(
                self.db.execute(
                    text("""
                select 1 from approval_step
                where request_no = :n and :p in (approver, delegate, acted_by)
                and status in ('pending', 'approved', 'rejected', 'returned') limit 1
            """),
                    {"n": no, "p": self.person},
                ).scalar()
            )
        )

    def _stores_request(self, no: str) -> bool:
        """Link Stores and ERP importers to the requests produced by their own workflows."""
        if (
            self.has("request", no, "material.manage", "replenishment.run")
            and self.db.execute(
                text("""
                select 1 from request r where r.no = :no and (
                    (r.requester = :person and r.channel = 'planning' and r.source_ref like 'replenishment:%')
                    or exists (select 1 from material_request_buy b where b.request_no = r.no)
                )
                """),
                {"no": no, "person": self.person},
            ).scalar()
        ):
            return True
        return bool(
            self.has("request", no, "demand.import")
            and self.db.execute(
                text("""
                select 1 from autopilot_demand_link purchase
                join autopilot_demand_link origin on origin.demand_id = purchase.demand_id
                  and origin.document_type = 'requirement' and origin.role = 'origin'
                join material_requirement q on q.id::text = origin.document_ref
                join demand_import i on i.id = q.import_id
                where purchase.document_type = 'request' and purchase.document_ref = :no
                  and q.source_kind in ('erp_pr', 'production_order', 'mrp', 'joiner')
                limit 1
                """),
                {"no": no},
            ).scalar()
        )

    def _order_decision(self, no: str) -> bool:
        if no not in self._decisions:
            self._decisions[no] = self._assigned_order(no)
        return self._decisions[no]

    def _assigned_order(self, no: str) -> bool:
        if not self.has("po", no, "decision_records.view") or not self.person:
            return False
        if (
            self.has("po", no, "po.approve")
            and self.db.execute(
                text("""
                select 1 from po p where p.no = :n and (
                    exists (select 1 from po_approval_step s where s.po_no = p.no
                       and :person in (s.approver, s.delegate, s.acted_by)
                       and s.status in ('pending', 'approved', 'rejected', 'returned'))
                    or exists (select 1 from award_decision a where a.rfq_no = p.rfq_no
                       and :person in (a.approver, a.delegate)
                       and a.status in ('waiting', 'approved', 'rejected'))
                )
            """),
                {"n": no, "person": self.person},
            ).scalar()
        ):
            return True
        if (
            self.has("po", no, "invoice.approve")
            and self.db.execute(
                text("""
                select 1 from invoice_line l join invoice_approval_step s on s.invoice_no = l.invoice_no
                where l.po_no = :n and :person in (s.approver, s.delegate, s.acted_by)
                and s.status in ('pending', 'approved', 'rejected') limit 1
            """),
                {"n": no, "person": self.person},
            ).scalar()
        ):
            return True
        if not self.has("po", no, "request.approve"):
            return False
        return bool(
            self.db.execute(
                text("""
                select 1 where exists (select 1 from po_request where po_no = :n)
                and not exists (
                    select 1 from po_request l where l.po_no = :n and not exists (
                        select 1 from approval_step s where s.request_no = l.request_no
                        and :p in (s.approver, s.delegate, s.acted_by)
                        and s.status in ('pending', 'approved', 'rejected', 'returned')
                    )
                )
            """),
                {"n": no, "p": self.person},
            ).scalar()
        )

    def can_read(self, kind: str, no: str) -> bool:
        if self.has(kind, no, *_READS[kind], "audit.view"):
            return True
        if kind == "request":
            return self._request(no)
        if kind == "rfq" and self.has(kind, no, "decision_records.view"):
            if (
                self.has(kind, no, "po.approve")
                and self.db.execute(
                    text("""
                    select 1 from award_decision where rfq_no = :no and decided_by = :uid
                      and status in ('approved', 'rejected') limit 1
                """),
                    {"no": no, "uid": str(self.user_id)},
                ).scalar()
            ):
                return True
            requests = (
                self.db.execute(
                    text("""
                    select request_no from rfq where no = :no and request_no is not null
                    union select request_no from rfq_line where rfq_no = :no and request_no is not null
                """),
                    {"no": no},
                )
                .scalars()
                .all()
            )
            if requests and all(self._request(request) for request in requests):
                return True
        if kind == "material_request" and self.person and self.has(kind, no, "request.view_own"):
            return bool(
                self.db.execute(
                    text("select 1 from material_request where no = :no and requested_by = :person"),
                    {"no": no, "person": self.person},
                ).scalar()
            )
        if kind == "invoice" and self.person and self.has(kind, no, "decision_records.view"):
            if self.db.execute(
                text("""
                select 1 from invoice_approval_step where invoice_no = :n and :p in (approver, delegate, acted_by)
                and status in ('pending', 'approved', 'rejected', 'returned') limit 1
            """),
                {"n": no, "p": self.person},
            ).scalar():
                return True
        if kind in {"po", "goods_receipt", "invoice"} and self.has(kind, no, "decision_records.view"):
            orders = self.orders(kind, no)
            if orders and None not in orders and all(self._order_decision(str(po)) for po in orders):
                return True
        if kind == "po" and self._open_commitment(no):
            return True
        if kind == "po" and self.has(kind, no, "plant_operations.view"):
            from p2p.platform.observation import manager_locations

            try:
                locations = manager_locations(self.db, self.user_id, "plant_operations.view")
            except HTTPException as error:
                if error.status_code != 403:
                    raise
                return False
            return bool(
                self.db.execute(
                    text(f"""
                select 1 from po p where p.no = :n and p.ship_to_location = any(:locations)
                  and p.sent_at is not null and {OPEN_ORDER_STATUS}
                  and exists (select 1 from po_line l {SERVICE_JOINS} where l.po_no = p.no
                              and {OPEN_LINE} and ({IS_SERVICE}) is not true)
            """),  # noqa: S608 - fixed SQL fragments
                    {"n": no, "locations": locations},
                ).scalar()
            )
        return False

    def _open_commitment(self, no: str) -> bool:
        if not self.has("po", no, "commitments.view"):
            return False
        sql = f"select 1 from po p where p.no = :n and {OPEN_ORDER}"  # noqa: S608 - fixed SQL fragment
        return bool(self.db.execute(text(sql), {"n": no}).scalar())

    def can_read_amount(self, kind: str, no: str) -> bool:
        if kind == "po":
            return (
                self.has(kind, no, *_FINANCIAL)
                or self._open_commitment(no)
                or (self.has(kind, no, "po.approve") and self._order_decision(no))
            )
        if kind in {"goods_receipt", "service_entry"}:
            return self.has(kind, no, "invoice.view", "payment.view", "audit.view")
        if kind in {"payment", "payment_run", "invoice"}:
            return self.has(kind, no, *_READS[kind], "audit.view")
        return True

    def link(self, kind: str, no: str) -> str:
        number = quote(no, safe="")
        if kind == "request" and (self.has(kind, no, "request.view", "request.view_own", "audit.view")):
            return f"#/requisitions/{number}"
        if kind == "rfq" and self.has(kind, no, *permissions.QUOTATIONS, "audit.view"):
            return f"#/rfqs/{number}"
        return f"#/track/{number}?view=document"

    def chain(self, kind: str, no: str, *, activity: bool = False) -> dict[str, Any] | None:
        raw = trace.chain(self.db, no)
        if raw is None:
            return None
        stages = []
        people = trace.People(self.db)
        for stage in raw["stages"]:
            key = stage["stage"]
            visible = []
            restricted = False
            for item in stage["items"]:
                number = item["no"]
                if not self.can_read(key, number):
                    restricted = True
                    continue
                row = {field: item[field] for field in ("no", "date", "status", "qty", "amount", "who")}
                row["who"] = people.display(item["who"])
                if key == "request" and not row["who"]:
                    row["who"] = "Requester not recorded"
                row["href"] = self.link(key, number)
                if not self.can_read_amount(key, number):
                    row.update(amount=None, amount_restricted=item["amount"] is not None)
                visible.append(row)
            if visible and key in _QUANTITIES:
                lines: dict[str, list[dict[str, Any]]] = defaultdict(list)
                for line in rows(self.db, _QUANTITIES[key], nos=[item["no"] for item in visible]):
                    lines[line.pop("no")].append(line)
                for item in visible:
                    item["quantities"] = lines[item["no"]]
            stages.append({"stage": key, "title": stage["title"], "items": visible, "restricted": restricted})
        result = {"document": no, "kind": kind, "stages": stages}
        if activity:
            from p2p.invoices import track_activity

            result.update(track_activity.build(self, stages))
        self._put_milestones(stages, people)
        return result

    def _put_milestones(self, stages: list[dict[str, Any]], people: trace.People) -> None:
        for kind, table, column, title in (
            ("request", "approval_step", "request_no", "Requisition Approval"),
            ("po", "po_approval_step", "po_no", "Order Approval"),
            ("invoice", "invoice_approval_step", "invoice_no", "Invoice Approval"),
        ):
            stage = next((stage for stage in stages if stage["stage"] == kind), None)
            if stage is None or not stage["items"]:
                continue
            ids = [item["no"] for item in stage["items"]]
            approvals = rows(
                self.db,
                f"select {column} as no, acted_at as date, status, coalesce(acted_by, approver) as actor "  # noqa: S608
                f"from {table} where {column} = any(:nos) and status in ('pending', 'approved', 'rejected', 'returned') "
                "order by acted_at nulls last, id",
                nos=ids,
            )
            if approvals:
                stages.insert(
                    stages.index(stage) + 1,
                    {
                        "stage": kind + "_approval",
                        "title": title,
                        "items": [
                            {
                                "no": r["no"],
                                "date": r["date"],
                                "status": r["status"],
                                "who": people.display(people(r["actor"])),
                            }
                            for r in approvals
                        ],
                    },
                )
            if kind == "po":
                acknowledgements = rows(
                    self.db,
                    """
                    select p.no, case when v.version is null then p.acknowledged_at else v.acknowledged_at end as date,
                        coalesce(s.trade_name, s.legal_name) as supplier,
                        case when v.ack_via = 'app' then v.acknowledged_by end as actor
                    from po p left join po_version v on v.po_no = p.no and v.version = p.version
                    join supplier s on s.code = p.supplier_code
                    where p.no = any(:nos)
                      and (case when v.version is null then p.sent_at else v.sent_at end) is not null order by p.no
                    """,
                    nos=ids,
                )
                if acknowledgements:
                    milestones = [
                        {
                            "no": r["no"],
                            "date": r["date"],
                            "status": "acknowledged" if r["date"] else "awaiting_acknowledgement",
                            "who": (people.display(people(r["actor"])) or r["supplier"]) if r["date"] else None,
                        }
                        for r in acknowledgements
                    ]
                    after = stages.index(stage) + (2 if approvals else 1)
                    stages.insert(after, {"stage": "acknowledgement", "title": "Acknowledgement", "items": milestones})

    def document(self, kind: str, no: str) -> dict[str, Any] | None:
        chain = self.chain(kind, no)
        if chain is None:
            return None
        for stage in chain["stages"]:
            if stage["stage"] == kind:
                for item in stage["items"]:
                    if item["no"] == no:
                        allowed = self.can_read_amount(kind, no)
                        lines = rows(self.db, _DETAIL_LINES[kind], no=no) if kind in _DETAIL_LINES else []
                        if not allowed:
                            for line in lines:
                                line.pop("unit_price", None)
                                line.pop("amount", None)
                        if kind == "material_request" and lines:
                            source = lines[0]["source"]
                            if source and not self.can_read("production_order", source):
                                for line in lines:
                                    line.pop("source", None)
                        facts = rows(self.db, _DETAIL_FACTS[kind], no=no) if kind in _DETAIL_FACTS else []
                        return {
                            **item,
                            "title": stage["title"],
                            "kind": kind,
                            "lines": lines,
                            **(facts[0] if facts else {}),
                        }
        return None


OPEN_LINE = "l.status in ('open', 'part_received') and l.qty > l.received_qty + l.short_closed_qty"
OPEN_ORDER_STATUS = "p.status in ('approved', 'sent', 'acknowledged', 'part_received')"
OPEN_ORDER = f"""{OPEN_ORDER_STATUS}
    and exists (select 1 from po_line l where l.po_no = p.no and {OPEN_LINE})"""  # noqa: S608 - fixed SQL fragments

_DETAIL_LINES = {
    "production_order": """select coalesce(i.name, 'Finished product') as description, p.qty, i.base_uom as uom
                           from production_order p left join item i on i.code = p.product_code
                           where p.order_no = :no""",
    "material_request": """select coalesce(i.name, 'Material') as description, l.need_qty as qty, l.uom,
                                   l.need_by as due, l.reserved_qty, l.issued_qty, m.order_no as source,
                                   m.source_kind, checked.from_stock, checked.uncovered as short_qty
                           from material_request_line l join material_request m on m.no = l.mr_no
                           left join item i on i.code = l.item_code
                           left join lateral (
                               select coalesce(s.counted_qty, s.from_stock) as from_stock, s.uncovered
                               from stock_check_line s join stock_check c on c.id = s.check_id
                               where s.mr_line_id = l.id and c.status = 'confirmed' order by c.id desc limit 1
                           ) checked on true
                           where l.mr_no = :no order by l.line_no""",
    "request": """select coalesce(i.name, l.free_text, 'Requested item') as description, l.qty, l.uom,
                        l.need_by as due, l.est_price as unit_price,
                        case when l.est_source like 'contract %' then 'Contract price'
                             when l.est_source like 'last price paid%' then 'Last price paid'
                             when l.est_source = 'average_paid' then 'Average paid, last 12 months'
                             when l.est_source like 'standard price%' then 'Standard price' end as price_basis
                  from request_line l left join item i on i.code = l.item_code
                  where l.request_no = :no order by l.line_no""",
    "rfq": """select description, qty, uom, need_by as due from rfq_line where rfq_no = :no order by line_no""",
    "po": """select description, qty, uom, coalesce(promised_date, need_by) as due,
                    unit_price, taxable as amount from po_line where po_no = :no order by line_no""",
    "goods_receipt": """select l.description, g.qty_received as qty, l.uom, g.qty_accepted as accepted,
                              g.qty_rejected as rejected
                       from gr_line g join po_line l on l.po_no = g.po_no and l.line_no = g.po_line_no
                       where g.gr_no = :no order by g.po_line_no""",
    "service_entry": """select l.description, e.qty_accepted as qty, l.uom from service_entry e
                        join po_line l on l.po_no = e.po_no and l.line_no = e.po_line_no where e.no = :no""",
    "invoice": """select description, qty, uom, unit_price, taxable as amount
                  from invoice_line where invoice_no = :no order by line_no""",
}

# Both trace screens use these line quantities. Numbers are only queried for visible documents.
_QUANTITIES = {
    "production_order": """select p.order_no as no, coalesce(i.name, p.product_code) as item, p.qty, i.base_uom as uom
                           from production_order p left join item i on i.code = p.product_code
                           where p.order_no = any(:nos)""",
    "material_request": """select l.mr_no as no, coalesce(i.name, l.item_code) as item, l.need_qty as qty, l.uom
                           from material_request_line l left join item i on i.code = l.item_code
                           where l.mr_no = any(:nos) order by l.mr_no, l.line_no""",
    "request": """select l.request_no as no, coalesce(i.name, l.free_text, l.item_code) as item, l.qty, l.uom
                  from request_line l left join item i on i.code = l.item_code
                  where l.request_no = any(:nos) order by l.request_no, l.line_no""",
    "rfq": """select rfq_no as no, coalesce(description, item_code) as item, qty, uom from rfq_line
              where rfq_no = any(:nos) order by rfq_no, line_no""",
    "po": """select po_no as no, coalesce(description, item_code) as item, qty, uom from po_line
             where po_no = any(:nos) order by po_no, line_no""",
    "supplier_return": """select r.return_no as no, coalesce(r.description, r.item_code) as item, r.qty, r.uom
                          from supplier_return_line r where r.return_no = any(:nos) order by r.return_no, r.line_no""",
    "goods_receipt": """select g.gr_no as no, coalesce(l.description, l.item_code) as item, g.qty_received as qty, l.uom,
                        g.qty_accepted as accepted, g.qty_rejected as rejected, g.qty_refused as refused
                        from gr_line g join po_line l on l.po_no = g.po_no and l.line_no = g.po_line_no
                        where g.gr_no = any(:nos) order by g.gr_no, g.po_line_no""",
    "service_entry": """select e.no, coalesce(l.description, l.item_code) as item, e.qty_accepted as qty, l.uom
                        from service_entry e join po_line l on l.po_no = e.po_no and l.line_no = e.po_line_no
                        where e.no = any(:nos)""",
    "invoice": """select invoice_no as no, description as item, qty, uom from invoice_line
                  where invoice_no = any(:nos) order by invoice_no, line_no""",
}

_DETAIL_FACTS = {
    "po": """select coalesce(s.trade_name, s.legal_name) as supplier, loc.name as plant
             from po p join supplier s on s.code = p.supplier_code
             left join location loc on loc.code = p.ship_to_location where p.no = :no""",
    "goods_receipt": """select loc.name as plant from goods_receipt g
                        left join location loc on loc.code = g.location_code where g.no = :no""",
    "invoice": """select coalesce(s.trade_name, s.legal_name) as supplier,
                         i.supplier_invoice_no as supplier_reference, i.due_date
                  from invoice i join supplier s on s.code = i.supplier_code where i.no = :no""",
}
