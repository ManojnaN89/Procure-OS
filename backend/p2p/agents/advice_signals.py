"""Read the company records used as evidence for the day-to-day recommendation cards."""

import json
import re
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any
from urllib.parse import quote, urlencode

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.agents import ai_feed, ai_insights, capabilities
from p2p.approvals import budget, workflow
from p2p.formulas import ai_insights as rules
from p2p.formulas.calendar import IST
from p2p.formulas.money import format_inr, format_qty
from p2p.formulas.money import round_money as q2
from p2p.formulas.orders import net_unit_price
from p2p.formulas.replenishment import USAGE_DAYS
from p2p.formulas.sourcing import pick_contract_price
from p2p.invoices import payment, reconciliation
from p2p.platform import permissions
from p2p.platform.routing import TenantContext
from p2p.platform.rows import rows
from p2p.receiving import stock
from p2p.requests import duplicates, estimates, replenishment, shortfall
from p2p.sourcing import price_history, price_review
from p2p.sourcing.service import contract_options

D = Decimal
ACTIONS = (
    "request.create",
    "request.view_own",
    "request.approve",
    "rfq.create",
    "po.create",
    "stock.issue",
    "material.manage",
    *permissions.INVOICES,
    "payment.propose",
    "payment.approve",
    "mrp.run",
)
PATHS = {
    "request": "requisitions",
    "rfq": "rfqs",
    "contract": "contracts",
    "supplier": "vendors",
    "invoice": "invoices",
    "material_request": "material-requests",
}
TERMINAL_REQUEST = ("cancelled", "rejected", "closed")
_INR_AMOUNT = re.compile(r"^(-?₹) ?(?=[0-9][0-9,]*\.[0-9]{2}$)")


def format_money_facts(facts: list[dict[str, Any]], *, spaced: bool = False) -> list[dict[str, Any]]:
    """Set the rupee spacing in amounts that occupy an entire fact value."""
    prefix = r"\g<1> " if spaced else r"\g<1>"
    return [
        {**fact, "value": _INR_AMOUNT.sub(prefix, value)} if isinstance(value := fact["value"], str) else fact
        for fact in facts
    ]


@dataclass(frozen=True)
class Signal:
    rule: str
    kind: str
    ref: str
    part: str
    title: str
    summary: str
    facts: list[dict[str, Any]]
    group: tuple[str | None, ...] = ()

    @property
    def subject(self) -> dict[str, Any]:
        return {"type": self.kind, "ref": self.ref, "version": None}

    @property
    def href(self) -> str:
        if self.kind == "stock_item":
            item, location = self.ref.split("|")
            return "#/inventory?" + urlencode({"location": location, "search": item, "advice_item": self.ref})
        if self.kind == "forecast":
            return "#/mrp?" + urlencode({"forecast": self.ref})
        return f"#/{PATHS[self.kind]}/{quote(self.ref, safe='')}"

    @property
    def basis(self) -> str:
        # Keep the evidence fingerprint used by cards stored before the change in display spacing.
        return json.dumps(format_money_facts(self.facts, spaced=True), sort_keys=True, ensure_ascii=False)


def signal(
    rule: str,
    kind: str,
    ref: str,
    part: str,
    title: str,
    summary: str,
    *facts: tuple[str, Any] | tuple[str, Any, dict[str, Any]],
    group: tuple[str | None, ...] = (),
) -> Signal:
    subject = {"type": kind, "ref": ref, "version": None}
    evidence = [
        ai_feed.fact(str(i), fact[0], fact[1], fact[2] if len(fact) == 3 else subject)
        for i, fact in enumerate(facts, 1)
    ]
    return Signal(rule, kind, ref, part, title, summary, format_money_facts(evidence), group)


def ref(kind: str, key: str) -> dict[str, str]:
    return {"type": kind, "ref": key}


def _org(db: Session, ctx: TenantContext) -> str | None:
    return workflow.org_code_of(db, ctx.user_id)


def _request_access(db: Session, ctx: TenantContext, request: dict[str, Any], org: str | None) -> tuple[bool, bool]:
    if not org or request["status"] in TERMINAL_REQUEST:
        return False, False
    place, dep = request["ship_to_location"], request["department_code"]
    own = org in (request["requester"], request["owner_code"], request["on_behalf_of"]) and any(
        permissions.can(db, ctx.user_id, action, location=place, department=dep)
        for action in ("request.create", "request.view_own")
    )
    approver = (
        request["status"] == "submitted"
        and permissions.can(
            db,
            ctx.user_id,
            "request.approve",
            location=place,
            department=dep,
        )
        and db.execute(
            text("""
            select 1 from approval_step where request_no = :no and round = :round and status = 'pending'
            and coalesce(delegate, approver) = :org
        """),
            {"no": request["no"], "round": request["approval_round"], "org": org},
        ).scalar()
        is not None
    )
    return own, approver


def _related_requests(
    db: Session,
    ctx: TenantContext,
    request: dict[str, Any],
    lines: list[dict[str, Any]],
    day: date,
) -> Iterator[Signal]:
    no = request["no"]
    created = request["created_at"].astimezone(IST).date()
    for dup in duplicates.find_duplicates(db, no):
        if dup.kind != "same_items":
            continue
        other = rows(db, "select created_at from request where no = :no", no=dup.other_request)[0]
        other_day = other["created_at"].astimezone(IST).date()
        if not ai_feed.can_read(db, ctx.user_id, ref("request", dup.other_request)):
            continue
        if not rules.within_days(min(other_day, created), max(other_day, created), rules.DUPLICATE_DAYS):
            continue
        yield signal(
            "request_duplicate",
            "request",
            no,
            dup.other_request,
            "Possible duplicate request",
            f"Request {dup.other_request} includes the same item within {rules.DUPLICATE_DAYS} days. Review it before proceeding.",
            ("Other request", dup.other_request, ref("request", dup.other_request)),
            ("Other request raised", other_day),
            (
                "Matching items",
                ", ".join(str(line["name"]) for line in dup.lines if line["name"]) or "Same catalogue item",
            ),
        )
    pairs: set[str] = set()
    for line in lines:
        matches = rows(
            db,
            """
            select r.no from request_line l join request r on r.no = l.request_no
            where l.item_code = :item and r.no <> :no and l.status in ('open', 'sourcing')
            and r.status in ('draft', 'submitted', 'approved', 'returned')
            and coalesce(l.delivery_location, r.ship_to_location) = :location
            and l.uom is not distinct from :uom order by r.created_at desc, r.no
        """,
            item=line["item_code"],
            no=no,
            location=line["place"],
            uom=line["uom"],
        )
        other_request = next(
            (match for match in matches if ai_feed.can_read(db, ctx.user_id, ref("request", match["no"]))),
            None,
        )
        if other_request and other_request["no"] not in pairs:
            other = other_request["no"]
            pairs.add(other)
            pair = _combine_request_pair(db, no, other)
            if pair is not None:
                yield pair
        yield from _alternative(db, line, day)


def _combine_request_pair(db: Session, no: str, other: str) -> Signal | None:
    first, second = sorted((no, other))
    matches = rows(
        db,
        """
        with open_lines as (
            select l.*, coalesce(l.delivery_location, r.ship_to_location) as place
            from request_line l join request r on r.no = l.request_no
            where r.no in (:first, :second) and l.status in ('open', 'sourcing')
            and r.status in ('draft', 'submitted', 'approved', 'returned')
        )
        select l.request_no, l.qty, l.uom, i.name, l.place
        from open_lines l join item i on i.code = l.item_code
        where exists (
            select 1 from open_lines m where m.request_no <> l.request_no and m.item_code = l.item_code
            and m.place = l.place and m.uom is not distinct from l.uom
        )
        order by l.request_no, l.line_no
        """,
        first=first,
        second=second,
    )
    if not matches:
        return None
    return signal(
        "combine_request",
        "request",
        no,
        other,
        "Combine open requests",
        f"Review requests {first} and {second} for items going to the same delivery location.",
        ("First request", first, ref("request", first)),
        ("Second request", second, ref("request", second)),
        *(
            (
                line["name"],
                f"{_quantity_words(line['qty'], line['uom'])} at {line['place']} on {line['request_no']}",
                ref("request", line["request_no"]),
            )
            for line in matches
        ),
    )


def _quantity_words(qty: Decimal, uom: str | None) -> str:
    return f"{format_qty(qty)} {uom or ''}".strip()


def _alternative(db: Session, line: dict[str, Any], day: date) -> Iterator[Signal]:
    item, qty, uom, place, current = (line[k] for k in ("item_code", "qty", "uom", "place", "est_price"))
    if current is None:
        return
    contract = pick_contract_price(contract_options(db, item, uom, day, place), qty)
    candidates: list[tuple[Decimal, str, dict[str, Any]]] = []
    if contract:
        candidates.append((contract.price, "an active contract", ref("contract", contract.contract_code)))
    for sub in rows(
        db,
        """
        select i.code, i.name, i.standard_price from item_substitute s join item i on i.code = s.substitute_code
        where s.item_code = :item and coalesce(i.active, true) and (i.base_uom = :uom or i.purchase_uom = :uom)
    """,
        item=item,
        uom=uom,
    ):
        estimate = estimates.for_item(db, sub["code"], uom, qty, day, sub["standard_price"], place)
        if estimate:
            candidates.append((estimate.price, sub["name"] or "an approved substitute", ref("item", sub["code"])))
    best = min(candidates, key=lambda candidate: (candidate[0], candidate[1]), default=None)
    if best is not None and rules.price_premium(current, best[0]) is not None:
        price, name, source = best
        yield signal(
            "request_alternative",
            "request",
            line["request_no"],
            str(line["line_no"]),
            "Lower-cost alternative",
            f"Review {name} for {line['item_name']} at ₹{q2(price):,.2f} per unit.",
            ("Item", line["item_name"]),
            ("Current estimate", f"₹{q2(current):,.2f}"),
            ("Alternative price", f"₹{q2(price):,.2f}", source),
            ("Estimated saving", f"₹{q2((current - price) * qty):,.2f}"),
        )


def _suppliers_recent(db: Session, supplier: str, place: str, day: date) -> tuple[int, int]:
    observed = rows(
        db,
        """
        select g.no, (g.gate_entry_at at time zone 'Asia/Kolkata')::date as received,
               min(l.promised_date) as promised
        from goods_receipt g join po p on p.no = g.po_no join gr_line gl on gl.gr_no = g.no
        join po_line l on l.po_no = gl.po_no and l.line_no = gl.po_line_no
        where p.supplier_code = :supplier and p.ship_to_location = :place and g.status = 'posted'
          and l.promised_date is not null and (g.gate_entry_at at time zone 'Asia/Kolkata')::date <= :day
        group by g.no, g.gate_entry_at order by g.gate_entry_at desc, g.no desc limit :count
    """,
        supplier=supplier,
        place=place,
        day=day,
        count=rules.DELIVERY_COUNT,
    )
    return rules.delivery_history([(delivery["received"], delivery["promised"]) for delivery in observed])


def _supplier_documents(db: Session, supplier: str, day: date) -> list[dict[str, Any]]:
    found = rows(
        db,
        """
        select doc_type, max(expires_on) as expiry from supplier_document where supplier_code = :supplier
        and verified group by doc_type having count(*) = count(expires_on)
          and max(expires_on) is not null order by expiry, doc_type
    """,
        supplier=supplier,
    )
    return [doc for doc in found if rules.within_days(day, doc["expiry"], rules.DOCUMENT_NOTICE_DAYS)]


def _review_request(
    db: Session,
    request: dict[str, Any],
    lines: list[dict[str, Any]],
    day: date,
) -> Iterator[Signal]:
    no = request["no"]
    for group in budget.check_request(db, no, day):
        used = group.check.used_pct
        threshold = group.warn_pct
        if used is not None and rules.budget_exceeded(used, threshold):
            yield signal(
                "request_budget",
                "request",
                no,
                f"{group.gl_code}:{group.holder}:{group.period}",
                "Budget warning",
                f"This request would take spending above the {threshold.normalize():f}% budget warning level.",
                ("Budget used after request", f"{q2(used)}%"),
                ("Warning level", f"{threshold.normalize():f}%"),
                ("Budget", f"₹{q2(group.check.budget or D(0)):,.2f}"),
                ("Committed before request", f"₹{q2(group.check.committed):,.2f}"),
            )
    suppliers: set[tuple[str, str]] = set()
    for line in lines:
        chosen = request["preferred_supplier"]
        if not chosen:
            contract = pick_contract_price(
                contract_options(db, line["item_code"], line["uom"], day, line["place"]),
                line["qty"],
            )
            chosen = contract.supplier_code if contract else None
        if chosen:
            suppliers.add((chosen, line["place"]))
    for supplier, location in sorted(suppliers):
        late, count = _suppliers_recent(db, supplier, location, day)
        docs = _supplier_documents(db, supplier, day)
        if not late and not docs:
            continue
        name = _supplier_name(db, supplier)
        yield signal(
            "approver_supplier",
            "request",
            no,
            f"{supplier}:{location}",
            "Supplier risk",
            f"Review {name} before approval. "
            + (f"{late} of {count} recent deliveries were late. " if late else "")
            + ("Verified documents are nearing expiry." if docs else ""),
            ("Supplier", name, ref("supplier", supplier)),
            ("Late deliveries", late),
            ("Recent deliveries", count),
            *((("Earliest document expiry", docs[0]["expiry"]), ("Documents expiring", len(docs))) if docs else ()),
        )


def requests(db: Session, ctx: TenantContext, target: str | None, day: date) -> Iterator[Signal]:
    org = _org(db, ctx)
    if not org:
        return
    found = rows(
        db,
        """
        select r.* from request r where (cast(:target as text) is null or r.no = :target)
        and (r.requester = :org or r.owner_code = :org or r.on_behalf_of = :org or exists (
            select 1 from approval_step s where s.request_no = r.no and s.round = r.approval_round
            and s.status = 'pending' and coalesce(s.delegate, s.approver) = :org
        )) and r.status not in ('cancelled', 'rejected', 'closed')
        order by r.created_at desc, r.no limit 40
    """,
        target=target,
        org=org,
    )
    for request in found:
        own, approve = _request_access(db, ctx, request, org)
        if not (own or approve):
            continue
        lines = rows(
            db,
            """
            select l.*, coalesce(l.delivery_location, r.ship_to_location) as place, i.name as item_name
            from request_line l join request r on r.no = l.request_no join item i on i.code = l.item_code
            where l.request_no = :no and l.status in ('open', 'sourcing') order by l.line_no
        """,
            no=request["no"],
        )
        yield from _related_requests(db, ctx, request, lines, day)
        if approve:
            yield from _review_request(db, request, lines, day)


def _supplier_name(db: Session, code: str) -> str:
    name = db.execute(
        text("select coalesce(trade_name, legal_name) from supplier where code = :code"),
        {"code": code},
    ).scalar()
    return str(name or "Recommended supplier")


def _at_place(db: Session, ctx: TenantContext, location: str, *actions: str) -> bool:
    return any(permissions.can(db, ctx.user_id, action, location=location) for action in actions)


def buyer_rfqs(db: Session, ctx: TenantContext, target: str | None, day: date) -> Iterator[Signal]:
    org = _org(db, ctx)
    found = rows(
        db,
        """
        select f.no, f.status, f.buyer, f.delivery_location as place, f.legal_entity_code,
               f.delivery_terms, f.payment_terms_proposed, f.due_date
        from rfq f where f.kind = 'operational' and f.status in ('draft', 'sent') and f.due_date >= :day
        order by f.created_at desc, f.no
    """,
        day=day,
    )
    allowed = {
        f["no"]: f
        for f in found
        if (not f["buyer"] or f["buyer"] in (org, str(ctx.user_id), f"user:{ctx.user_id}"))
        and ai_feed.can_act_on(db, ctx.user_id, ref("rfq", f["no"]), "rfq.create")
    }
    if not allowed or (target and target not in allowed):
        return
    lines = rows(
        db,
        """
        select l.*, i.name, coalesce(l.need_by, r.due_date) as delivery_by
        from rfq_line l join rfq r on r.no = l.rfq_no join item i on i.code = l.item_code
        where l.rfq_no = any(:rfqs) order by l.rfq_no, l.line_no
    """,
        rfqs=list(allowed),
    )
    groups: dict[tuple[str | None, ...], dict[str, dict[str, Any]]] = {}
    for line in lines:
        f = allowed[line["rfq_no"]]
        if f["status"] == "draft":
            key = (
                line["item_code"],
                line["uom"],
                f["place"],
                f["legal_entity_code"],
                f["delivery_terms"],
                f["payment_terms_proposed"],
            )
            groups.setdefault(key, {})[f["no"]] = line
    for group, members in groups.items():
        if len(members) < rules.RFQ_COUNT or (target and target not in members):
            continue
        rfqs = sorted(members)
        no = rfqs[0]
        line = members[no]
        first_delivery = min(member["delivery_by"] for member in members.values())
        yield signal(
            "consolidate_rfqs",
            "rfq",
            no,
            "|".join(rfqs),
            "Consolidate quotation requests",
            f"Review combining {len(rfqs)} draft quotation requests for {line['name']} with the same delivery requirements.",
            ("Quotation requests", len(rfqs)),
            ("Item", line["name"]),
            ("Earliest delivery needed", first_delivery),
            *((f"Quotation request {i}", rfq, ref("rfq", rfq)) for i, rfq in enumerate(rfqs, 1)),
            group=group,
        )
    for line in lines:
        no = line["rfq_no"]
        if target and target != no:
            continue
        yield from _quote_prices(db, line, allowed[no]["place"], day)


def _quote_prices(db: Session, line: dict[str, Any], place: str, day: date) -> Iterator[Signal]:
    last = price_history.last_paid_at(db, line["item_code"], place, line["uom"], day)
    if last is None or last.price <= 0:
        return
    offers = rows(
        db,
        """
        select q.no, coalesce(s.trade_name, s.legal_name) as supplier, l.unit_price, l.discount_pct
        from quote q join quote_line l on l.quote_no = q.no
        join supplier s on s.code = q.supplier_code
        where q.rfq_no = :rfq and l.rfq_line_no = :line and q.received_on <= :day
        and (q.valid_until is null or q.valid_until >= :day)
        and (l.item_code is null or l.item_code = :item)
        and q.revision = (select max(x.revision) from quote x where x.rfq_no = q.rfq_no
                          and x.supplier_code = q.supplier_code and x.received_on <= :day)
        order by q.no
    """,
        rfq=line["rfq_no"],
        line=line["line_no"],
        day=day,
        item=line["item_code"],
    )
    for offer in offers:
        net = net_unit_price(offer["unit_price"], offer["discount_pct"])
        premium = rules.price_premium(net, last.price)
        if premium is not None:
            yield signal(
                "quote_above_last",
                "rfq",
                line["rfq_no"],
                f"{offer['no']}:{line['line_no']}",
                "Quote above last price",
                f"The quote for {line['name']} is {q2(premium)}% above the last price paid.",
                ("Supplier", offer["supplier"] or "Quoting supplier"),
                ("Quote", offer["no"], ref("quote", offer["no"])),
                ("Net quote price per unit", format_inr(net)),
                ("Last price paid per unit", format_inr(last.price), ref("po", last.po_no)),
                ("Price difference", f"{q2(premium)}%"),
            )


def buyer_contracts(db: Session, ctx: TenantContext, target: str | None, day: date) -> Iterator[Signal]:
    found = rows(
        db,
        """
        select p.id, p.contract_code, p.item_code, p.location_code, p.region_code, i.name, p.price
        from price_record p join contract c on c.code = p.contract_code join item i on i.code = p.item_code
        where p.status = 'active' and c.status = 'active' and p.price > 0
        and p.valid_from <= :day and (p.valid_to is null or p.valid_to >= :day)
        and c.valid_from <= :day and (c.valid_to is null or c.valid_to >= :day)
        and (cast(:target as text) is null or c.code = :target) order by p.id
    """,
        day=day,
        target=target,
    )
    locations = rows(db, "select code, region_code from location")
    for row in found:
        scoped = [
            loc["code"]
            for loc in locations
            if (not row["location_code"] or loc["code"] == row["location_code"])
            and (not row["region_code"] or loc["region_code"] == row["region_code"])
        ]
        if not any(_at_place(db, ctx, loc, "po.create", "rfq.create") for loc in scoped):
            continue
        if price_review.buyer_for(db, ctx.slug, row["item_code"]) != ctx.user_id:
            continue
        checked = price_review.assess(db, row["id"], day)
        market = checked.gap.market
        premium = rules.price_premium(row["price"], market)
        if premium is not None and checked.gap.sources >= checked.rule.min_sources and market is not None:
            yield signal(
                "contract_above_market",
                "contract",
                row["contract_code"],
                str(row["id"]),
                "Contract price above market",
                f"The contract price for {row['name']} is {q2(premium)}% above market. Review it for renegotiation or quotations.",
                ("Item", row["name"]),
                ("Contract price per unit", format_inr(row["price"])),
                ("Verified market price per unit", format_inr(market)),
                ("Price difference", f"{q2(premium)}%"),
                ("Verified sources", checked.gap.sources),
            )


def buyer_suppliers(db: Session, ctx: TenantContext, target: str | None, day: date) -> Iterator[Signal]:
    org = _org(db, ctx)
    found = rows(
        db,
        """
        select distinct p.supplier_code, p.ship_to_location as place, l.name
        from po p join location l on l.code = p.ship_to_location
        where (cast(:target as text) is null or p.supplier_code = :target)
        and (p.buyer is null or p.buyer = any(:buyers)) order by p.supplier_code, p.ship_to_location
    """,
        target=target,
        buyers=[v for v in (org, str(ctx.user_id), f"user:{ctx.user_id}") if v],
    )
    for row in found:
        code, place = row["supplier_code"], row["place"]
        if not _at_place(db, ctx, place, "po.create", "rfq.create"):
            continue
        late, count = _suppliers_recent(db, code, place, day)
        if late:
            name = _supplier_name(db, code)
            yield signal(
                "late_supplier",
                "supplier",
                code,
                place,
                "Late supplier deliveries",
                f"{name} delivered late on {late} of the last {count} deliveries to {row['name']}.",
                ("Supplier", name),
                ("Delivery location", row["name"]),
                ("Late deliveries", late),
                ("Deliveries reviewed", count),
            )


def stock_items(db: Session, ctx: TenantContext, target: str | None, day: date) -> Iterator[Signal]:
    item, _, location = (target or "").partition("|")
    if target and not (item and location):
        return
    lines = [
        line
        for line in stock.stock_levels(db, location=location or None, item=item or None)
        if _at_place(db, ctx, line.location_code, "stock.issue", "material.manage")
    ]
    if not lines:
        return
    places = {line.location_code for line in lines}
    usage = replenishment.recent_usage(db, day, places)
    deliveries = rows(
        db,
        """
        select l.item_code, po.ship_to_location, min(coalesce(l.promised_date, l.need_by)) as next_day
        from po_line l join po on po.no = l.po_no
        where po.status in ('sent', 'acknowledged', 'part_received')
        and l.status in ('open', 'part_received') and l.qty > l.received_qty + l.short_closed_qty
        and po.ship_to_location = any(:places) and l.item_code is not null
        group by l.item_code, po.ship_to_location
    """,
        places=sorted(places),
    )
    next_days = {(r["item_code"], r["ship_to_location"]): r["next_day"] for r in deliveries}
    for line in lines:
        key = (line.item_code, line.location_code)
        used, next_day = usage.get(key, D(0)), next_days.get(key)
        if next_day is not None and rules.stock_runs_out(line.free, used, USAGE_DAYS, day, next_day):
            free_qty = _quantity_words(max(line.free, D(0)), line.uom)
            used_qty = _quantity_words(used, line.uom)
            yield signal(
                "stock_runout",
                "stock_item",
                "|".join(key),
                "",
                "Stock may run out",
                f"{line.item_name} has {free_qty} available. Usage was {used_qty} in the last {USAGE_DAYS} days. "
                f"Stock may run out before the next delivery on {next_day.isoformat()}.",
                ("Item", line.item_name),
                ("Delivery location", line.location_name),
                ("Free stock", free_qty),
                (f"Used in the last {USAGE_DAYS} days", used_qty),
                ("Next delivery", next_day),
            )


def _invoice_scope(db: Session, ctx: TenantContext, no: str, actions: tuple[str, ...]) -> bool:
    found = rows(
        db,
        """
        select distinct coalesce(l.location_code, p.ship_to_location) as place, r.department_code as department
        from invoice_line l left join po p on p.no = l.po_no left join request r on r.no = p.request_no
        where l.invoice_no = :no
    """,
        no=no,
    ) or [{"place": None, "department": None}]
    return all(
        any(
            permissions.can(db, ctx.user_id, action, location=line["place"], department=line["department"])
            for action in actions
        )
        for line in found
    )


def invoices(db: Session, ctx: TenantContext, target: str | None, day: date) -> Iterator[Signal]:
    action = (*permissions.INVOICES, "payment.propose", "payment.approve")
    if not permissions.can_any(db, ctx.user_id, *action):
        return
    due = {
        row["invoice"]: row
        for row in reconciliation.msme_due(db, day, rules.MSME_NOTICE_DAYS)
        if rules.within_days(day, row["deadline"], rules.MSME_NOTICE_DAYS)
    }
    found = rows(
        db,
        """
        select i.no, i.status, i.payment_block, i.booked_at, i.in_run, i.suspect_of, i.duplicate_of, i.total,
               t.discount_pct
        from invoice i join supplier s on s.code = i.supplier_code
        left join payment_terms t on t.code = s.payment_terms_code
        where i.type = 'invoice' and i.status not in ('paid', 'cancelled')
        and (cast(:target as text) is null or i.no = :target)
        order by i.received_on desc, i.no
    """,
        target=target,
    )
    for inv in found:
        no = inv["no"]
        if not _invoice_scope(db, ctx, no, action):
            continue
        duplicate = inv["duplicate_of"] or inv["suspect_of"]
        if duplicate and _invoice_scope(db, ctx, duplicate, action):
            yield signal(
                "duplicate_invoice",
                "invoice",
                no,
                "",
                "Possible duplicate invoice",
                f"Review this invoice alongside invoice {duplicate} before booking or payment.",
                ("Possible duplicate", duplicate, ref("invoice", duplicate)),
                ("Invoice total", format_inr(inv["total"])),
            )
        if no in due:
            record = due[no]
            yield signal(
                "msme_due",
                "invoice",
                no,
                "",
                "MSME payment due soon",
                f"Payment to {record['supplier']} is due within {rules.MSME_NOTICE_DAYS} days.",
                ("Supplier", record["supplier"]),
                ("Statutory deadline", record["deadline"]),
                ("Invoice total", format_inr(record["total"])),
            )
        if (
            inv["status"] == "approved"
            and inv["payment_block"] == "none"
            and inv["booked_at"]
            and not inv["in_run"]
            and inv["discount_pct"]
            and inv["discount_pct"] > 0
        ):
            payable = payment.payable(db, no, day)
            if payable.discount > 0 and payable.window_end is not None:
                pct = f"{inv['discount_pct'].normalize():f}%"
                yield signal(
                    "early_discount",
                    "invoice",
                    no,
                    "",
                    "Early-payment discount",
                    f"A {pct} discount is available if this invoice is paid by {payable.window_end:%d %b %Y}.",
                    ("Discount", pct),
                    ("Pay by", payable.window_end),
                    ("Estimated saving", format_inr(payable.discount)),
                )


def shortages(db: Session, ctx: TenantContext, target: str | None, day: date) -> Iterator[Signal]:
    lines = rows(
        db,
        """
        select m.id, m.item_code, i.name, m.mr_no, m.need_by, m.uom, r.order_no,
               r.location_code, r.department_code, r.source_kind
        from material_request_line m join material_request r on r.no = m.mr_no join item i on i.code = m.item_code
        where r.source_kind in ('production_order', 'mrp') and m.status = 'open'
        and (cast(:target as text) is null or r.no = :target) order by m.need_by, m.id
    """,
        target=target,
    )
    allowed = [
        line
        for line in lines
        if permissions.can(
            db,
            ctx.user_id,
            "mrp.run",
            location=line["location_code"],
            department=line["department_code"],
        )
    ]
    figures = shortfall.figures(db, sorted({line["mr_no"] for line in allowed}), day)
    for line in allowed:
        current = figures.get(line["id"])
        if current is None:
            continue
        cover = current["cover"]
        missing = cover.short + cover.at_risk
        if missing > 0:
            production = line["source_kind"] == "production_order"
            label = "Production order" if production else "Material request"
            number = line["order_no"] if production else line["mr_no"]
            source = ref("production_order" if production else "material_request", number)
            yield signal(
                "material_shortage",
                "material_request",
                line["mr_no"],
                str(line["id"]),
                "Material shortage",
                f"{line['name']} is short for {label.lower()} {number} on {line['need_by']:%d %b %Y}.",
                (label, number, source),
                ("Item", line["name"]),
                ("Needed by", line["need_by"]),
                ("Short on need-by date", _quantity_words(missing, line["uom"])),
                ("Incoming by need-by date", _quantity_words(cover.timely, line["uom"])),
            )


def forecasts(db: Session, ctx: TenantContext, target: str | None, day: date) -> Iterator[Signal]:
    config = capabilities.policy_at(db, "forecast.demand", day)["parameters"]
    if not config:
        return
    months = capabilities.int_param(config, "history_months")
    scale = capabilities.int_param(config, "quantity_scale", minimum=0)
    start = rules.month_at(day, 0)
    end = rules.month_at(day, capabilities.int_param(config, "horizon_months"))
    plans = rows(
        db,
        """
        select p.product_code, i.name, p.location_code, l.name as place, p.period, sum(p.qty) as planned
        from product_demand p join item i on i.code = p.product_code join location l on l.code = p.location_code
        where p.kind = 'demand_plan' and p.status is distinct from 'cancelled' and p.source is distinct from 'forecast'
        and p.period between :start and :end
        and (cast(:target as text) is null or p.product_code || '|' || p.location_code || '|' || p.period = :target)
        group by p.product_code, i.name, p.location_code, l.name, p.period order by p.period, p.product_code
    """,
        start=start.strftime("%Y-%m"),
        end=end.strftime("%Y-%m"),
        target=target,
    )
    for plan in plans:
        item, place, period = (plan[k] for k in ("product_code", "location_code", "period"))
        if not _at_place(db, ctx, place, "mrp.run"):
            continue
        series = ai_insights.forecast_history(db, item, place, day, months)
        calculation = rules.forecast([D(row["qty"]) if row["qty"] is not None else None for row in series], {}, scale)
        if calculation and rules.forecast_above_plan(calculation[0], plan["planned"]):
            quantity = calculation[0]
            month = date.fromisoformat(f"{period}-01")
            key = f"{item}|{place}|{period}"
            yield signal(
                "forecast_above_plan",
                "forecast",
                key,
                "",
                "Demand forecast above plan",
                f"The demand forecast for {plan['name']} is above the {month:%B %Y} plan.",
                ("Item", plan["name"]),
                ("Location", plan["place"]),
                ("Planning month", month),
                ("Forecast quantity", quantity),
                ("Planned quantity", plan["planned"]),
                ("Months of usage in forecast", months),
            )


DETECTORS = {
    "request": (("request.create", "request.view_own", "request.approve"), requests),
    "rfq": (("rfq.create",), buyer_rfqs),
    "contract": (("po.create", "rfq.create"), buyer_contracts),
    "supplier": (("po.create", "rfq.create"), buyer_suppliers),
    "stock_item": (("stock.issue", "material.manage"), stock_items),
    "invoice": ((*permissions.INVOICES, "payment.propose", "payment.approve"), invoices),
    "material_request": (("mrp.run",), shortages),
    "forecast": (("mrp.run",), forecasts),
}


def candidates(db: Session, ctx: TenantContext, day: date, kind: str | None, target: str | None) -> Iterator[Signal]:
    granted = set(permissions.granted(db, ctx.user_id))
    for name, (actions, detector) in DETECTORS.items():
        if (kind is None or name == kind) and granted.intersection(actions):
            yield from detector(db, ctx, target, day)
