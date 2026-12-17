"""The one Decisions inbox: everything waiting for a decision from one person, read only.

Nothing is decided here. Each item comes from the service that already owns that decision: an approval step of a
request or an order, a period award, a proposal (supplier status, a setup change, a payment run, a blocked invoice),
the store's confirmation of a check, and the service a requester confirms. The screen shows one list, oldest first,
with what the decision is, what it is worth, how long it has waited in working days, and where it is decided.
"""

from datetime import date, datetime
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

from sqlalchemy.orm import Session

from p2p.approvals import budget_periods
from p2p.approvals.workflow import org_code_of
from p2p.formulas.calendar import IST, BusinessCalendar
from p2p.formulas.kpis import working_days_between
from p2p.formulas.words import count
from p2p.invoices import release
from p2p.invoices.track import Reader
from p2p.masters import documents_and_contracts, supplier_status
from p2p.platform import permissions, proposals
from p2p.platform.rows import rows
from p2p.requests import drafts


def _supplier_link(invitations: dict[str, int], key: str, code: str) -> str:
    """A supplier that came through its invitation is checked on Finance's Suppliers page; the rest on the old one."""
    if key == "to_verify" and code in invitations:
        return f"#/finance-suppliers/{invitations[code]}"
    return f"#/supplier-checks?supplier={code}"


def _waited(since: datetime | None, today: date, calendar: BusinessCalendar) -> int:
    """Working days from the day the decision started waiting (in India's day) up to the business day."""
    return 0 if since is None else working_days_between(since.astimezone(IST).date(), today, calendar)


def _item(
    kind: str,
    label: str,
    *,
    what: str,
    record: str,
    link: str,
    detail: str = "",
    value: Decimal | None = None,
    since: datetime | None,
    today: date,
    calendar: BusinessCalendar,
) -> dict[str, Any]:
    """One decision, in the words of the screen: what it is, what it is worth, how long it has waited."""
    return {
        "kind": kind,
        "kind_label": label,
        "what": what,
        "detail": detail,
        "record": record,
        "value": str(value.quantize(Decimal("0.01"))) if value is not None else None,
        "since": since.isoformat() if since is not None else None,
        "age_days": _waited(since, today, calendar),
        "link": link,
    }


def _request_approvals(db: Session, org: str, today: date, cal: BusinessCalendar) -> list[dict[str, Any]]:
    out = []
    for r in rows(
        db,
        f"select r.no, r.total_value, d.name as department, r.submitted_at, s.step, {drafts.REQUESTER_LABEL} as requester, "  # noqa: S608
        "(select count(*) from approval_step x where x.request_no = r.no and x.round = r.approval_round) as steps "
        "from approval_step s join request r on r.no = s.request_no left join org_user u on u.code = r.requester "
        "left join department d on d.code = r.department_code where s.status = 'pending' "
        "and s.round = r.approval_round and r.status = 'submitted' and (s.approver = :o or s.delegate = :o "
        "or (s.delegate is null and r.requester is distinct from :o and exists (select 1 from delegation g "
        "where g.from_user = s.approver and g.to_user = :o and 'approvals' = any(g.covers) "
        "and g.start_date <= :today and (g.end_date is null or g.end_date >= :today)))) "  # the deputy's range has started
        # as `approvals.workflow._acting` refuses: a person who approved a step of the round does not decide another
        "and not exists (select 1 from approval_step done where done.request_no = r.no "
        "and done.round = r.approval_round and done.status = 'approved' and done.acted_by = :o) "
        "order by r.submitted_at nulls last, r.no",
        o=org,
        today=today,
    ):
        where = [f"step {r['step']} of {r['steps']}"]
        if r["department"]:
            where.append(r["department"])
        out.append(
            _item(
                "request_approval",
                "Request approval",
                what=r["no"],
                record=r["no"],
                link=f"#/requisitions/{r['no']}",
                detail=" · ".join(where),
                value=r["total_value"],
                since=r["submitted_at"],
                today=today,
                calendar=cal,
            )
            | {"requester": r["requester"]}
        )
    return out


def _order_approvals(db: Session, org: str, today: date, cal: BusinessCalendar) -> list[dict[str, Any]]:
    out = []
    for r in rows(
        db,
        "select p.no, p.taxable, p.created_at, coalesce(s.trade_name, s.legal_name) as supplier, a.step "
        "from po_approval_step a join po p on p.no = a.po_no join supplier s on s.code = p.supplier_code "
        "where a.status = 'pending' and a.round = p.approval_round and p.status = 'submitted' "
        "and (a.approver = :o or a.delegate = :o) order by p.created_at, p.no",
        o=org,
    ):
        out.append(
            _item(
                "order_approval",
                "Order approval",
                what=r["no"],
                record=r["no"],
                link=f"#/purchase-orders/{r['no']}",
                detail=f"step {r['step']} · {r['supplier']}",
                value=r["taxable"],  # before GST, as its approval band (owner, 11 Dec)
                since=r["created_at"],
                today=today,
                calendar=cal,
            )
        )
    return out


def _awards(db: Session, org: str, today: date, cal: BusinessCalendar) -> list[dict[str, Any]]:
    """A period award waiting for the person the po band names (not made by them)."""
    return [
        _item(
            "award",
            "Award",
            what=r["rfq_no"],
            record=r["rfq_no"],
            link=f"#/rfqs/{r['rfq_no']}",
            detail="the recommendation of what to award",
            value=r["value_taxable"],  # before GST, as the award proposals, the decision page and its approval band
            since=r["proposed_at"],
            today=today,
            calendar=cal,
        )
        | ({"supplier_name": r["suppliers"]} if r["suppliers"] else {})
        for r in rows(
            db,
            "select d.rfq_no, d.value_taxable, d.proposed_at, (select string_agg(distinct coalesce(nullif(s.trade_name, ''), "
            "s.legal_name), ' · ') from award a join supplier s on s.code = a.supplier_code where a.decision_id = d.id) "
            "as suppliers from award_decision d where d.status = 'waiting' "
            "and (d.approver = :o or d.delegate = :o) order by d.proposed_at",
            o=org,
        )
    ]


# what each proposal action is called on the list, and the screen that decides it
PROPOSALS = {
    "rfq.send": ("RFQ to send", "#/rfqs"),
    "rfq.award_approve": ("Award", "#/rfqs"),  # both open their RFQ: _award_row
    "rfq.award_short": ("Award with too few quotes", "#/rfqs"),
    "rfq.negotiation_plan": ("Negotiation plan", "#/rfqs"),
    "sourcing.agree_direct": ("Direct buy", "#/rfqs"),
    "sourcing.loosen_route": ("Looser buying route", "#/rfqs"),
    "payment_run.approve": ("Payment run", "#/payments"),
    "payment_run.cancel_file": ("Take back a bank file", "#/payments"),
    "invoice.release_block": ("Blocked invoice", "#/invoices"),
    "supplier.set_status": ("Supplier status", "#/vendors"),
    "supplier.set_bank": ("Supplier bank change", "#/vendors"),
    "supplier.approve_category": ("Supplier category", "#/vendors"),
    "po.accept_variance": ("Order variance", "#/purchase-orders"),
    "po.reduce_source": ("Reduce an order line", "#/purchase-orders"),
    "po.supplier_price": ("Supplier price change", "#/purchase-orders"),
    "po.invoice_price": ("Order amendment to the invoiced price", "#/purchase-orders"),
    "po.short_close": ("Close an order balance", "#/purchase-orders"),
    "contract.price_version": ("Contract price change", "#/contracts"),
    "receipt.unordered": ("Goods without an order", "#/receive-without-order"),
    "stock.safety_override": ("Use safety stock", "#/inventory"),
    "forward_buy.approve": ("Forward buy", "#/requisitions"),
    "budget.adjust": ("Budget change", "#/budgets-period-close/budgets"),
    "setup.change": ("Setup change", "#/configuration"),
    "advance.approve": ("Advance payment", "#/payments"),
}


AWARD_PROPOSALS = ("rfq.award_short", "rfq.award_approve")


def _award_row(db: Session, p: dict[str, Any], today: date) -> dict[str, Any]:
    """An award proposal names its RFQ (the row opens it), the suppliers it awards and their value before tax."""
    from p2p.orders import short_award  # noqa: PLC0415 - orders build on the platform, kept out of its import

    payload = dict(p["payload"] or {})
    rfq_no = str(payload.get("rfq") or payload.get("rfq_no") or "")
    if not rfq_no:
        return {}
    got: dict[str, Any] = {"link": f"#/rfqs/{rfq_no}", "rfq_no": rfq_no, "subject": rfq_no}
    if p["action"] == short_award.ACTION:
        try:
            shown = short_award.summary(db, payload, today)
        except Exception:  # noqa: BLE001 - the row still shows; the figures are a help, not the decision
            return got
        got.update(supplier_name=shown["suppliers"], reason=payload.get("reason"))
        if p["value"] is None:
            got["value"] = str(shown["value"].quantize(Decimal("0.01")))
    return got


def _proposals(db: Session, user_id: int, today: date, cal: BusinessCalendar) -> list[dict[str, Any]]:
    """A proposal waits for anyone who holds the permission it needs, never for the person who made it."""
    out = []
    reader = Reader(db, user_id)
    for p in rows(
        db,
        "select p.id, p.action, p.summary, p.value, p.created_at, p.payload, i.no as invoice_no, p.document, "
        "p.proposed_by_type, p.proposed_by_id, p.proposed_for, p.required_permission, "
        "s.code as supplier_code, coalesce(nullif(s.trade_name, ''), s.legal_name) as supplier_name, "
        "case when p.proposed_by_type = 'user' then coalesce(o.name, u.display_name) else 'an agent' end as asked_by "
        "from proposal p left join org_user o on p.proposed_by_type = 'user' and o.code = p.proposed_by_id "
        "left join user_profile u on p.proposed_by_type = 'user' "
        "and u.user_id = case when p.proposed_by_id ~ '^[0-9]{1,9}$' then cast(p.proposed_by_id as integer) end "
        "left join invoice i on p.action = 'invoice.release_block' and i.no = p.payload->>'invoice' "
        "left join supplier s on s.code = coalesce(i.supplier_code, p.payload->>'supplier') "
        "where p.status = 'pending' "
        "and (p.proposed_by_type <> 'user' or p.proposed_by_id is distinct from cast(:u as text)) "
        "and i.entered_by is distinct from cast(:u as text) "
        "and exists (select 1 from user_role ur "
        "join role_permission rp on rp.role = ur.role where ur.user_id = :u and rp.action = p.required_permission) "
        "order by p.created_at, p.id",
        u=user_id,
    ):
        if p["action"] in {"rfq.award_approve", "payment_run.approve"}:
            # The document's approval step names its decision maker.
            continue
        if p["action"] == "invoice.release_block" and release.decision_refusal(db, p["payload"] or {}, user_id):
            continue
        if p["action"] == "rfq.negotiation_plan":
            from p2p.sourcing.negotiation_ask import is_current, may_approve  # noqa: PLC0415 - sourcing builds on the platform

            if not may_approve(db, p["payload"] or {}, user_id):
                continue  # the plan waits for the approver the `po` rows named
            if not is_current(db, p["payload"] or {}, today):
                continue  # its figures moved (a new last price paid): closed when anyone acts on it, never approved
        if not proposals.may_decide(db, SimpleNamespace(**p), user_id):
            continue  # the same checks as the proposals list and approving: limit, segregation of duties, the guard
        label, link = PROPOSALS.get(p["action"], ("Review change", "#/decisions"))
        asked_by = p["asked_by"]
        value = p["value"]
        if p["action"] == "budget.adjust" and value is None:
            amount = (p["payload"] or {}).get("amount")
            if amount is not None:
                value = Decimal(str(amount))
        summary = p["summary"]
        if p["action"] == budget_periods.ADJUST:
            summary = budget_periods.adjustment_words(db, summary, p["payload"] or {})
        item = _item(
            p["action"],
            label,
            what=summary[:120],
            record=label,
            link=link,
            detail=f"asked by {asked_by}" if asked_by else "",
            value=value,
            since=p["created_at"],
            today=today,
            calendar=cal,
        )
        if p["action"] == "invoice.release_block":
            item["title"] = "Release blocked invoice"
            if p["invoice_no"] and reader.can_read("invoice", p["invoice_no"]):
                item.update(link=f"#/invoices/{p['invoice_no']}", supplier_name=p["supplier_name"])
        elif p["action"].startswith("supplier.") and p["supplier_name"]:
            item.update(title=p["supplier_name"], supplier_code=p["supplier_code"])
        elif p["action"] == "rfq.negotiation_plan":
            rfq_no = str((p["payload"] or {}).get("rfq_no") or "")
            item.update(link=f"#/rfqs/{rfq_no}?tab=negotiation", rfq_no=rfq_no, subject=rfq_no)
        elif p["action"] in AWARD_PROPOSALS:
            item.update(_award_row(db, p, today))
        item["proposal_id"] = p["id"]
        out.append(item)
    return out


def _store_checks(db: Session, today: date, cal: BusinessCalendar) -> list[dict[str, Any]]:
    """A check the storekeeper confirms: what it saw, and how much of it the shelf could not cover."""
    return [
        _item(
            "store_check",
            "Stock check to confirm",
            what=r["mr_no"],
            record=r["no"],
            link=f"#/store-check/{r['no']}",
            detail=(
                f"{r['order_no'] or 'No order'} · {count(r['short'], 'line')} short. "
                "Review the stock and shortages, then confirm the check."
            ),
            since=r["created_at"],
            today=today,
            calendar=cal,
        )
        for r in rows(
            db,
            "select c.no, c.mr_no, c.created_at, m.order_no, "
            "(select count(*) from stock_check_line l where l.check_id = c.id and l.uncovered > 0) as short "
            "from stock_check c join material_request m on m.no = c.mr_no where c.status = 'proposed' "
            "order by c.created_at, c.no",
        )
    ]


def _services(db: Session, org: str, today: date, cal: BusinessCalendar) -> list[dict[str, Any]]:
    """A service the person asked for, waiting for their confirmation (the confirmation is its receipt)."""
    from p2p.receiving import services  # noqa: PLC0415 - receiving builds on the platform, kept out of its import

    lines = services.open_lines(db, for_person=org)
    if not lines:
        return []
    sent = {
        r["no"]: r["sent_at"]
        for r in rows(
            db,
            "select no, sent_at from po where no = any(:nos)",
            nos=sorted({str(line["po_no"]) for line in lines}),
        )
    }
    return [
        _item(
            "service_confirmation",
            "Service confirmation",
            what=f"{line['po_no']} · {line['description']}",
            record=f"{line['po_no']} line {line['line_no']}",
            link="#/services",
            detail=f"{line['supplier']} · {line['left']} {line['uom'] or ''} left to confirm".replace("  ", " "),
            value=(Decimal(line["left"]) * Decimal(line["unit_price"])).quantize(Decimal("0.01")),
            since=sent.get(str(line["po_no"])),
            today=today,
            calendar=cal,
        )
        for line in lines
    ]


def inbox(db: Session, user_id: int, today: date, calendar: BusinessCalendar) -> dict[str, Any]:
    """Every decision waiting for this person, oldest first. The same item never appears twice."""
    org = org_code_of(db, user_id)
    items: list[dict[str, Any]] = []
    if org is not None:
        items += _request_approvals(db, org, today, calendar)
        items += _order_approvals(db, org, today, calendar)
        items += _awards(db, org, today, calendar)
        items += _services(db, org, today, calendar)
    items += _proposals(db, user_id, today, calendar)
    for contract in documents_and_contracts.awaiting_activation(db, user_id, today):
        code = contract["code"]
        items.append(
            _item(
                "contract.activate",
                "Contract activation",
                what="Review draft contract",
                record=code,
                link=f"#/contracts/{code}",
                detail=contract["supplier_name"] or "",
                value=contract["max_value"],
                since=None,
                today=today,
                calendar=calendar,
            )
        )
    supplier_work = supplier_status.onboarding_queue(db, user_id, today)
    invitations = {
        str(r["supplier_code"]): int(r["id"])
        for r in rows(db, "select supplier_code, id from supplier_invitation where supplier_code is not null")
    }
    for key, kind, title in (
        ("to_verify", "supplier.check", "Supplier checks"),
        ("to_activate", "supplier.activate", "Supplier activation"),
    ):
        for supplier in supplier_work[key]:
            if key == "to_activate" and not supplier["ready_to_activate"]:
                continue
            items.append(
                _item(
                    kind,
                    title,
                    what=supplier["name"] or supplier["id"],
                    record=supplier["id"],
                    link=_supplier_link(invitations, key, supplier["id"]),
                    since=None,
                    today=today,
                    calendar=calendar,
                )
            )
    if permissions.can_anywhere(db, user_id, "material.manage"):  # only the store decides a check
        items += _store_checks(db, today, calendar)
    items.sort(key=lambda i: (-int(i["age_days"]), str(i["kind"]), str(i["record"])))
    counted: dict[str, dict[str, Any]] = {}
    for i in items:
        seen = counted.setdefault(str(i["kind"]), {"kind": i["kind"], "kind_label": i["kind_label"], "count": 0})
        seen["count"] = int(seen["count"]) + 1
    return {
        "as_of": today.isoformat(),
        "total": len(items),
        "by_kind": sorted(counted.values(), key=lambda c: (-int(c["count"]), str(c["kind_label"]))),
        "items": items,
    }
