"""The invoice screens' API: what can be invoiced, entering an invoice, the exceptions, releasing a block, and the two
decisions on a bill without an order (authorise, approve, reject)."""

import json
from collections.abc import Callable
from datetime import date
from decimal import Decimal
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.agents import invoice_exceptions
from p2p.approvals import budget
from p2p.approvals.rules import band_label
from p2p.approvals.workflow import name_of
from p2p.formulas import matching
from p2p.formulas import payment as payment_rules
from p2p.formulas import quantities as input_rules
from p2p.formulas.calendar import business_today
from p2p.formulas.invoice_holds import (
    PRICE_CAUSE,
    WAITING_WORDS,
    hold_words,
    invoice_flags,
    order_difference,
    queue_of,
    waiting_for,
    ways_to_clear,
)
from p2p.formulas.matching import judge_line, tolerance_for
from p2p.formulas.money import format_qty, round_money
from p2p.formulas.orders import LineAmounts, order_totals, variance_pct
from p2p.invoices import non_po, payment, runs, tds, tolerances
from p2p.invoices import release as releases
from p2p.invoices import service as invoices
from p2p.invoices.trace import People
from p2p.orders import invoice_price
from p2p.platform import input_policy, routing, settings, timeline
from p2p.platform.permissions import INVOICES, PermissionDenied, can_anywhere, reads, refused, require
from p2p.platform.rows import rows as _rows
from p2p.receiving import kinds

router = APIRouter(prefix="/api", tags=["invoices"])
Db = Annotated[Session, Depends(routing.tenant_session)]
Ctx = Annotated[routing.TenantContext, Depends(routing.tenant_context)]


def _money(value: Any) -> str | None:
    return None if value is None else str(value)


def _num(value: Any, field: str, default: Decimal | None = None) -> Decimal:
    if value in (None, "") and default is not None:
        return default
    try:
        return input_rules.number(value, field.replace("_", " ").capitalize())
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None


def _date(value: Any, field: str) -> date:
    try:
        return input_rules.day(value, field)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None


@router.get("/invoicing/ready", dependencies=[reads("invoices")])
def ready_to_invoice(db: Db, ctx: Ctx, supplier: str | None = None) -> list[dict[str, Any]]:
    """Order lines with goods accepted that have not been invoiced yet, which is what an invoice can be entered against.
    A service line can be invoiced as soon as the order is with the supplier: the supplier bills before the requester has
    confirmed, and the match holds the invoice until the service is confirmed (two-way match)."""
    policy = input_policy.load(db)
    rows = _rows(
        db,
        "select l.po_no, l.line_no, l.description, l.item_code, l.uom, l.unit_price, l.gst_rate, l.qty, l.received_qty, "  # noqa: S608 - fixed fragments only
        f"case when {kinds.IS_SERVICE} then greatest(l.qty, l.received_qty) else l.received_qty end as billable, "
        f"coalesce({kinds.IS_SERVICE}, false) as service, i.category_code as item_category, i.base_uom, i.attributes, "
        "l.invoiced_qty, po.supplier_code, coalesce(s.trade_name, s.legal_name) as supplier, po.buyer_gstin, po.supplier_gstin, "
        "array(select distinct g.no from gr_line gl join goods_receipt g on g.no = gl.gr_no "
        "where gl.po_no = l.po_no and gl.po_line_no = l.line_no and g.status = 'posted' "
        "and gl.qty_accepted > coalesce(gl.qty_excess, 0) order by g.no) as receipts, "
        "(select name from ref_gst_state where code = left(po.buyer_gstin, 2)) as place_name "
        f"from po_line l join po on po.no = l.po_no join supplier s on s.code = po.supplier_code {kinds.SERVICE_JOINS} "
        f"where (l.received_qty > l.invoiced_qty or ({kinds.IS_SERVICE} and l.qty > l.invoiced_qty)) "
        "and l.status <> 'cancelled' and po.status not in ('draft', 'submitted', 'approved', 'cancelled') "
        "and (cast(:s as text) is null or po.supplier_code = :s) order by po.supplier_code, l.po_no, l.line_no limit 500",
        s=supplier,
    )
    return [
        {
            "po_no": r["po_no"],
            "line_no": r["line_no"],
            "name": r["description"],
            "item_code": r["item_code"],
            "uom": r["uom"],
            "whole_quantity": policy.whole(r["uom"], r["attributes"] if r["uom"] == r["base_uom"] else None),
            "supplier_code": r["supplier_code"],
            "supplier": r["supplier"],
            "unit_price": _money(r["unit_price"]),
            "gst_rate": _money(r["gst_rate"]),
            "available": format_qty(r["billable"] - r["invoiced_qty"]),
            "ordered": format_qty(r["qty"]),
            "received": format_qty(r["received_qty"]),
            "accepted_unbilled": format_qty(r["received_qty"] - r["invoiced_qty"]),
            "service": r["service"],
            "item_category": r["item_category"],
            "receipts": r["receipts"],
            "place_of_supply": r["buyer_gstin"][:2] if r["buyer_gstin"] else None,
            "place_of_supply_name": r["place_name"],
            "buyer_gstin": r["buyer_gstin"],
            "supplier_gstin": r["supplier_gstin"],
        }
        for r in rows
    ]


@router.get("/invoicing/preview")
def preview_order_invoice(
    db: Db,
    ctx: Annotated[routing.TenantContext, Depends(require("invoice.book"))],
    supplier: str,
    lines: Annotated[list[str], Query(min_length=1, max_length=100)],
    place: Annotated[str | None, Query(pattern=r"^[0-9]{2}$")] = None,
) -> dict[str, Any]:
    """Calculate a manual invoice's totals against the selected order lines without entering an invoice."""
    eligible = {(row["po_no"], row["line_no"]): row for row in ready_to_invoice(db, ctx, supplier)}
    policy = input_policy.load(db)
    supplier_rows = _rows(db, "select gstin, state_code, gst_reg_type from supplier where code = :s", s=supplier)
    if not supplier_rows:
        raise HTTPException(404, "Supplier not found")
    amounts: list[LineAmounts] = []
    rows: list[dict[str, Any]] = []
    supplier_tax = supplier_rows[0]
    try:
        version = tolerances.in_force(db, business_today())
    except tolerances.ToleranceError:
        version = None
    warnings: list[dict[str, Any]] = []

    for raw in lines:
        try:
            order, number, qty_text, price_text = raw.split(":")
            candidate = eligible[(order, int(number))]
        except (KeyError, ValueError):
            raise HTTPException(422, "Choose an eligible order line for this supplier") from None
        qty, price = _num(qty_text, "quantity"), _num(price_text, "unit price")
        try:
            policy.quantity(qty, candidate["uom"], whole=candidate["whole_quantity"])
            if price < 0:
                raise ValueError("Unit price must be zero or more.")
            policy.line_value(qty * price)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        if not amounts and place is None:
            place = candidate["place_of_supply"]
        taxable = (qty * price).quantize(Decimal("0.01"))
        split = invoices.expected_gst(
            order_rate=Decimal(candidate["gst_rate"]),
            taxable=taxable,
            registration=supplier_tax["gst_reg_type"],
            supplier_state=supplier_tax["state_code"] or (supplier_tax["gstin"] or "")[:2] or None,
            place_state=place,
            reverse_charge=False,
        )
        amounts.append(LineAmounts(taxable, split.cgst, split.sgst, split.igst))
        rows.append({"po_no": order, "line_no": int(number), "taxable": str(taxable)})
        if version:
            available = Decimal(candidate["accepted_unbilled"])
            verdict = judge_line(
                Decimal(candidate["unit_price"]),
                price,
                qty,
                available,
                tolerance_for(version.rows, candidate["item_category"]),
                service=candidate["service"],
            )
            for reason in verdict.reasons:
                warnings.append(
                    {
                        "item": candidate["name"],
                        "reason": reason,
                        "uom": candidate["uom"],
                        "order_price": candidate["unit_price"],
                        "billed_price": str(price),
                        "available": format_qty(available),
                        "billed": format_qty(qty),
                    }
                )
    totals = order_totals(amounts)
    total = totals.total.quantize(Decimal("1"))
    return {
        "lines": rows, "warnings": warnings,
        "taxable": str(totals.taxable), "cgst": str(totals.cgst), "sgst": str(totals.sgst),
        "igst": str(totals.igst), "round_off": str(total - totals.total), "total": str(total),
    }  # fmt: skip


def _block_why(db: Session, invoice: dict[str, Any], release_pending: bool = False) -> dict[str, Any] | None:
    if invoice["status"] != "blocked":
        return None
    block = invoice["payment_block"]
    cause = str(block).replace("_", " ").capitalize()
    code = str(block)
    action: str | None
    fix: str | None = None
    waiting = False  # only the goods are missing: shown as waiting, in a neutral tone, and still not payable
    if block == "duplicate":
        action = "Review the original invoice"
    else:
        found = invoice_exceptions.diagnose(db, invoice["no"])
        action = invoice_exceptions.NEXT_ACTION.get(found.fix) if found else None
        if found:
            cause = found.cause.replace("_", " ").capitalize()
            code, fix, waiting = found.cause, found.fix, found.waiting and not release_pending
    price = code == PRICE_CAUSE
    if invoice["block_reason"] == "GSTIN missing":
        cause = "GSTIN missing"
    elif cause in {"Wrong gstin", "Gstin mismatch"}:
        cause = "GSTIN does not match"
    return {
        "cause": cause,
        "next_action": action,
        "detail": invoice["block_reason"],
        "words": WAITING_WORDS if waiting else hold_words(code, cause),
        "waiting_for": waiting_for(
            fix, release_pending=release_pending, duplicate=block == "duplicate", cause=code
        ),  # fmt: skip
        "waiting": waiting,
        "code": code,
        # a price hold is the buyer's (owner 9 and 11 Dec): Finance sees who has it and has nothing to do on it
        "with": _price_holder(db, invoice["no"], release_pending) if price else None,
    }


def _price_holder(db: Session, no: str, release_pending: bool) -> dict[str, str] | None:
    """Who a price hold is with: the person a waiting price acceptance names, else the order's buyer."""
    if release_pending:
        found = db.execute(
            text(
                "select payload->>'approver', payload->>'band' from proposal where action = 'invoice.release_block' "
                "and status = 'pending' and payload->>'invoice' = :n"
            ),
            {"n": no},
        ).first()
        if found and found[0]:
            role = "Buyer" if found[1] == "buyer" else releases.role_of(db, str(found[0]))
            return {"code": str(found[0]), "name": name_of(db, str(found[0])), "role": role}
    buyer = db.execute(
        text(
            "select p.buyer from invoice_line l join po p on p.no = l.po_no where l.invoice_no = :n "
            "and p.buyer is not null order by p.no limit 1"
        ),
        {"n": no},
    ).scalar()
    return {"code": str(buyer), "name": name_of(db, str(buyer)), "role": "Buyer"} if buyer else None


def _releasing(db: Session) -> set[str]:
    """The invoices a release of the block has been asked for (a person decides, so they are not only waiting)."""
    return {
        r["invoice"]
        for r in _rows(
            db,
            "select payload->>'invoice' as invoice from proposal "
            "where action = 'invoice.release_block' and status = 'pending'",
        )
    }


def held_reasons(db: Session) -> dict[str, dict[str, Any]]:
    """Why each held invoice is held (`_block_why`), by invoice number."""
    releasing = _releasing(db)
    held = _rows(
        db, "select no, status, payment_block, block_reason from invoice where status = 'blocked' and type = 'invoice'"
    )
    return {r["no"]: why for r in held if (why := _block_why(db, r, r["no"] in releasing))}


def waiting_numbers(db: Session) -> set[str]:
    """The held invoices that only wait for their goods: the one reading every Finance count and list uses to leave
    them out (the invoice list's `queue` is `waiting` for exactly these)."""
    return {no for no, why in held_reasons(db).items() if why["waiting"]}


@router.get("/invoices")
def list_invoices(db: Db, ctx: Ctx, status: str | None = None, kind: str | None = None) -> list[dict[str, Any]]:
    if not invoices.can_read(db, ctx.user_id):
        raise refused(*INVOICES)
    rows = _rows(
        db,
        "select i.no, i.type, i.kind, i.category_code, c.name as category, i.supplier_code, "
        "coalesce(s.trade_name, s.legal_name) as supplier, i.supplier_invoice_no, "
        "i.invoice_date, i.received_on, i.channel, i.total, i.status, i.payment_block, i.block_reason, "
        "i.duplicate_of, i.due_date, i.entered_by, i.authoriser, i.authorised_on, s.payment_terms_code, "
        "s.msme_category, s.msme_agreement, s.agreed_payment_days, "
        "(select coalesce(a.delegate, a.approver) from invoice_approval_step a "
        "where a.invoice_no = i.no and a.status = 'pending' order by a.step limit 1) as approver, "
        "exists (select 1 from invoice_draft d where d.invoice_no = i.no and d.path = 'qr') as from_qr, "
        "array(select distinct l.po_no from invoice_line l where l.invoice_no = i.no "
        "and l.po_no is not null order by l.po_no) as orders, "
        "(select p.buyer from invoice_line l join po p on p.no = l.po_no where l.invoice_no = i.no "
        "order by p.no limit 1) as buyer, "
        "(i.status = 'approved' and exists (select 1 from audit_event a where a.entity = 'invoice' "
        "and a.entity_id = i.no and a.action = 'invoice.match' and a.after->>'result' = 'blocked') "
        "and not exists (select 1 from audit_event a where a.entity = 'invoice' and a.entity_id = i.no "
        "and a.action = 'invoice.match' and a.after->>'result' = 'blocked' "
        "and a.after->'reasons' is distinct from cast(:qty_only as jsonb)) "
        "and not exists (select 1 from payment_allocation p where p.invoice_no = i.no)) as goods_arrived, "
        "array(select distinct g.no from invoice_line l join gr_line gl on gl.po_no = l.po_no "
        "and gl.po_line_no = l.po_line_no join goods_receipt g on g.no = gl.gr_no "
        "where l.invoice_no = i.no and g.status = 'posted' and gl.qty_accepted > coalesce(gl.qty_excess, 0) "
        "order by g.no) as receipts "
        "from invoice i join supplier s on s.code = i.supplier_code "
        "left join item_category c on c.code = i.category_code "
        "where (cast(:st as text) is null or i.status = :st) and (cast(:k as text) is null or i.kind = :k) "
        "order by i.created_at desc, i.no desc limit 500",
        st=status,
        k=kind,
        qty_only=json.dumps([matching.QTY]),
    )

    people = People(db)
    limits = payment.msme_limits(db)
    releasing = _releasing(db)
    out = []
    for r in rows:
        why = _block_why(db, r, r["no"] in releasing)
        waiting = bool(why and why["waiting"])
        price = bool(why and why["code"] == PRICE_CAUSE)
        out.append(r | {"why": why, "queue": queue_of(r["status"], waiting, r["goods_arrived"], price)})
    return [
        {
            "queue": r["queue"],
            "to_check": r["queue"] == "new",
            "goods_arrived": r["goods_arrived"],
            "buyer": people(r["buyer"]),
            "owner": people.display(people(r["approver"] or r["authoriser"] or r["entered_by"])),
            "next_action": why["next_action"]
            if (why := r["why"])
            else "Goods received: the invoice is ready to pay"
            if r["goods_arrived"]
            else {
                "received": "Check and match the invoice",
                "matched": "Review the match",
                "awaiting_authorisation": "Verify the supply and authorise the invoice",
                "awaiting_approval": "Review and decide on the invoice",
            }.get(r["status"]),
            "block_why": r["why"],
            "id": r["no"],
            "type": r["type"],
            "kind": r["kind"],
            "category": r["category"],
            "supplier_code": r["supplier_code"],
            "supplier": r["supplier"],
            "msme": r["msme_category"] in {"small", "micro"},
            "number": r["supplier_invoice_no"],
            "date": r["invoice_date"].isoformat(),
            "received_on": r["received_on"].isoformat(),
            "channel": r["channel"],
            "from_qr": r["from_qr"],
            "orders": r["orders"],
            "receipts": r["receipts"],
            "total": _money(r["total"]),
            "status": r["status"],
            "block": r["payment_block"],
            "reason": r["block_reason"],
            "duplicate_of": r["duplicate_of"],
            "due_date": due.isoformat()
            if (
                due := r["due_date"]
                or (payment.invoice_due(db, r, limits) if r["type"] == "invoice" and r["status"] == "blocked" else None)
            )
            else None,
        }
        for r in out
    ]


def _match_basis(
    line: dict[str, Any],
    result: dict[str, Any],
    tolerance: tolerances.ToleranceSet | None,
) -> dict[str, Any]:
    # Price variance was saved with the judgement. Order quantities on old matches are only available as of now.
    billed_rate = Decimal(line["unit_price"]) - Decimal(line["discount"] or 0)
    compared_rate = billed_rate - Decimal(result["price_var"]) if result["price_var"] is not None else None
    version = tolerance_for(tolerance.rows, line["item_category"]) if tolerance else None
    return {
        "ordered_qty": format_qty(line["ordered_qty"]),
        "received_qty": format_qty(line["received_qty"]),
        "arrived_qty": format_qty(line["arrived_qty"]) if line["arrived_qty"] is not None else None,
        "order_rate": _money(line["order_price"]),
        "compared_rate": _money(compared_rate),
        "billed_rate": _money(billed_rate),
        "rate_pct": _money(variance_pct(billed_rate, compared_rate)) if compared_rate is not None else None,
        "compared_taxable": _money(round_money(compared_rate * line["qty"])) if compared_rate is not None else None,
        "price_pct_limit": _money(version.price_pct) if version else None,
        "price_abs_limit": _money(version.price_abs) if version else None,
        "qty_pct_limit": str(version.qty_pct) if version else None,
        "gst_abs_limit": _money(version.tax_line_abs) if version else None,
    }


def _payment_details(db: Session, invoice: dict[str, Any], user_id: int) -> dict[str, Any] | None:
    if invoice["type"] != "invoice":
        return None
    deadline = None
    if invoice["booked_at"] and invoice["msme_category"] in payment_rules.MSME_CATEGORIES:
        deadline = payment_rules.msme_deadline(
            payment.accepted_on(db, invoice),
            bool(invoice["msme_agreement"]),
            invoice["agreed_payment_days"],
            payment.msme_limits(db),
        )
    waiting = tds.status_of(db, invoice["no"]) if invoice["booked_at"] else None
    recorded = _rows(
        db,
        "select p.no, p.run_no, p.status, coalesce(p.value_date, p.paid_on) as value_date, "
        "greatest(a.amount - a.discount, 0) as amount "
        "from payment_allocation a join payment p on p.no = a.payment_no where a.invoice_no = :n "
        "and (p.recorded_at is not null or p.paid_on is not null or p.settled_at is not null) "
        "order by p.created_at, p.no",
        n=invoice["no"],
    )
    return {
        "pay_by": invoice["pay_by"].isoformat() if invoice["pay_by"] else None,
        "run": invoice["in_run"],
        "recorded": [{**row, "amount": _money(row["amount"])} for row in recorded],
        "msme_deadline": deadline.isoformat() if deadline else None,
        "tds_amount": _money(invoice["tds_amount"]) if invoice["booked_at"] else None,
        "tds_status": waiting,
        "tds_proposed": _money(
            sum(
                (Decimal(row["amount"]) for row in tds.summary(db, invoice["no"]) if row["status"] == "proposed"),
                Decimal("0.00"),
            )
        )
        if waiting
        else None,
        "can_plan": invoice["status"] == "approved"
        and can_anywhere(db, user_id, "payment.propose")
        and runs.invoice_problem(db, invoice["no"], business_today(), 0, ignore_window=True) is None,
    }


@router.get("/invoices/non-po/options")
def non_po_options(
    db: Db,
    ctx: Annotated[routing.TenantContext, Depends(require("invoice.book"))],
    supplier: str | None = None,
) -> list[dict[str, Any]]:
    """The categories a supplier may bill without an order, with their limits, documents, GL and a proposed cost centre."""
    today = business_today()
    rules = non_po.approved_categories(db, supplier, today) if supplier else non_po.rules_in_force(db, today)
    return [
        {
            "category": r.category_code,
            "name": r.category_name,
            "max_value": _money(r.max_value),
            "supporting_doc": r.supporting_doc,
            "gl_code": r.gl_code,
            "version": r.version,
            "cost_centre_code": non_po.last_cost_centre(db, supplier, r.category_code) if supplier else None,
        }
        for r in rules
    ]


def _ways(db: Session, invoice: dict[str, Any], release: dict[str, Any]) -> list[dict[str, str]]:
    """The three ways to clear a price hold, each with who decides (owner 11 Dec)."""
    holder = _price_holder(db, invoice["no"], False)
    variance = release.get("variance")
    return ways_to_clear(
        supplier=str(invoice["supplier"]),
        buyer=holder["name"] if holder else None,
        variance=Decimal(variance) if variance is not None else None,
        accept_by=release.get("approver_name"),
        accept_role=release.get("role"),
        accept_rule=release.get("rule"),
        accept_on_invoice=release.get("band") != "amend",
    )


def _pending_releases(db: Session, no: str) -> list[dict[str, Any]]:
    return _rows(
        db,
        "select id, summary from proposal where action = 'invoice.release_block' and status = 'pending' "
        "and payload->>'invoice' = :n",
        n=no,
    )


def may_decide_price(db: Session, user_id: int, *, price_hold: bool, pending: bool) -> bool:
    """The buyer's call on a price hold: it must be one, with no acceptance already waiting, and the person may create orders."""
    return price_hold and not pending and can_anywhere(db, user_id, "po.create")


def can_decide_price_on(db: Session, user_id: int, no: str) -> bool:
    """`can_decide_price` of the invoice record, asked without building the record."""
    found = _rows(db, "select no, status, payment_block, block_reason from invoice where no = :n", n=no)
    if not found:
        return False
    pending = bool(_pending_releases(db, no))
    held_why = _block_why(db, found[0], pending)
    return may_decide_price(db, user_id, price_hold=bool(held_why and held_why["code"] == PRICE_CAUSE), pending=pending)


@router.get("/invoices/{no}")
def get_invoice(no: str, db: Db, ctx: Ctx) -> dict[str, Any]:
    if not invoices.can_read(db, ctx.user_id, no):
        raise refused(*INVOICES)
    rows = _rows(
        db,
        "select i.*, coalesce(s.trade_name, s.legal_name) as supplier, c.name as category_name, "
        "exists (select 1 from invoice_draft d where d.invoice_no = i.no and d.path = 'qr') as from_qr, "
        "cc.name as cost_centre_name, s.msme_category, s.msme_agreement, s.agreed_payment_days, s.payment_terms_code, "
        "(select name from ref_gst_state where code = i.place_of_supply) as place_of_supply_name "
        "from invoice i join supplier s on s.code = i.supplier_code "
        "left join item_category c on c.code = i.category_code left join cost_centre cc on cc.code = i.cost_centre_code "
        "where i.no = :n",
        n=no,
    )
    if not rows:
        raise HTTPException(404, "Not found")
    i = rows[0]
    lines = _rows(
        db,
        "select l.*, pl.gst_rate as order_gst_rate, pl.qty as ordered_qty, pl.unit_price as order_price, "
        "pl.received_qty, it.category_code as item_category, "
        "(select sum(gl.qty_received) from gr_line gl join goods_receipt g on g.no = gl.gr_no "
        "where gl.po_no = l.po_no and gl.po_line_no = l.po_line_no and g.status = 'posted') as arrived_qty "
        "from invoice_line l "
        "left join po_line pl on pl.po_no = l.po_no and pl.line_no = l.po_line_no "
        "left join item it on it.code = pl.item_code "
        "where l.invoice_no = :n order by l.line_no",
        n=no,
    )
    charges = _rows(db, "select * from invoice_charge where invoice_no = :n order by id", n=no)
    results = _rows(
        db,
        "select m.*, v.effective_from as tolerance_from from match_result m "
        "left join tolerance_version v on v.version = m.tolerance_version where m.invoice_no = :n order by m.id",
        n=no,
    )
    pending = _pending_releases(db, no)
    documents = _rows(
        db,
        """
        with attached as (
            select kind, document_id from invoice_document_link where invoice_no = :n
            union select 'copy', document_id from invoice_draft where invoice_no = :n and status = 'applied'
            union select 'copy', id from document where linked_type = 'invoice' and linked_id = :n
        )
        select a.kind, a.document_id, d.filename, d.doc_type from attached a
        join document d on d.id = a.document_id order by a.kind, a.document_id
        """,
        n=no,
    )
    line_by_no = {ln["line_no"]: ln for ln in lines if ln["ordered_qty"] is not None}
    versions = {
        version: tolerances.of_version(db, version)
        for version in {result["tolerance_version"] for result in results if result["tolerance_version"] is not None}
    }
    receipts = _rows(
        db,
        "select distinct g.no from invoice_line l join gr_line gl on gl.po_no = l.po_no "
        "and gl.po_line_no = l.po_line_no join goods_receipt g on g.no = gl.gr_no "
        "where l.invoice_no = :n and g.status = 'posted' and gl.qty_accepted > coalesce(gl.qty_excess, 0) order by g.no",
        n=no,
    )
    release = releases.release_view(db, no)
    deductions = (
        [row for row in tds.summary(db, no) if row["status"] != "cancelled"]
        if i["status"] == "blocked" and i["type"] == "invoice"
        else []
    )
    confirmed_tax = (
        i["status"] == "blocked"
        and i["type"] == "invoice"
        and i["booked_at"] is not None
        and all(row["status"] == "confirmed" for row in deductions)
    )
    payable = payment.payable(db, no, business_today()) if confirmed_tax and (release["allowed"] or pending) else None
    can_work = can_anywhere(db, ctx.user_id, "invoice.match")
    can_authorise, can_approve = non_po.may(db, no, ctx.user_id) if i["kind"] == "non_po" else (False, False)
    checks = budget.check_invoice(db, no, business_today()) if i["kind"] == "non_po" else []
    held_why = _block_why(db, i, bool(pending))
    price_hold = bool(held_why and held_why["code"] == PRICE_CAUSE)
    detail: dict[str, Any] = {
        "id": i["no"],
        "type": i["type"],
        "kind": i["kind"],
        "category": i["category_code"],
        "category_name": i["category_name"],
        "cost_centre": i["cost_centre_code"],
        "cost_centre_name": i["cost_centre_name"],
        "gl_code": lines[0]["gl_code"] if i["kind"] == "non_po" and lines else None,
        "supplier_code": i["supplier_code"],
        "supplier": i["supplier"],
        "number": i["supplier_invoice_no"],
        "date": i["invoice_date"].isoformat(),
        "fy": i["fy"],
        "status": i["status"],
        "block": i["payment_block"],
        "reason": i["block_reason"],
        "block_why": held_why,
        "duplicate_of": i["duplicate_of"],
        "suspect_of": i["suspect_of"],
        "not_duplicate_reason": i["not_duplicate_reason"],
        "authoriser": i["authoriser"],
        "authoriser_name": name_of(db, i["authoriser"]) if i["authoriser"] else None,
        "authorised_by": i["authorised_by"],
        "authorised_on": i["authorised_on"].isoformat() if i["authorised_on"] else None,
        "approved_by": i["approved_by"],
        "approval_rule": {
            "code": i["approval_rule_code"],
            "version": i["approval_rule_version"],
            "band": band_label(db, "non_po_invoice", i["approval_rule_code"], i["approval_rule_version"]),
        }  # fmt: skip
        if i["approval_rule_code"]
        else None,
        "over_budget_reason": i["over_budget_reason"],
        "steps": non_po.steps(db, no) if i["kind"] == "non_po" else [],
        "budget": [c.as_json() for c in checks],
        "documents": documents,
        "ref_invoice_no": i["ref_invoice_no"],
        "supplier_gstin": i["supplier_gstin"],
        "buyer_gstin": i["buyer_gstin"],
        "place_of_supply": i["place_of_supply"],
        "place_of_supply_name": i["place_of_supply_name"],
        "reverse_charge": bool(i["reverse_charge"]),
        "irn": i["irn"],
        "eway_bill_no": i["eway_bill_no"],
        "channel": i["channel"],
        "from_qr": i["from_qr"],
        "receipts": [r["no"] for r in receipts],
        "tax_at_source": _money(i["tds_amount"]) if confirmed_tax else None,
        "to_pay_if_released": _money(payable.net) if payable else None,
        "received_on": i["received_on"].isoformat(),
        "due_date": due.isoformat()
        if (
            due := i["due_date"]
            or (
                payment.invoice_due(db, i, payment.msme_limits(db))
                if i["type"] == "invoice" and i["status"] == "blocked"
                else None
            )
        )
        else None,
        "payment": _payment_details(db, i, ctx.user_id),
        "taxable": _money(i["taxable"]),
        "cgst": _money(i["cgst"]),
        "sgst": _money(i["sgst"]),
        "igst": _money(i["igst"]),
        "round_off": _money(i["round_off"]),
        "total": _money(i["total"]),
        "lines": [
            {
                "line_no": ln["line_no"],
                "po_no": ln["po_no"],
                "po_line_no": ln["po_line_no"],
                "name": ln["description"],
                "hsn_sac": ln["hsn_sac"],
                "qty": format_qty(ln["qty"]),
                "uom": ln["uom"],
                "unit_price": _money(ln["unit_price"]),
                "gst_rate": _money(ln["gst_rate"]),
                "taxable": _money(ln["taxable"]),
                "category": ln["category_code"],
                "cost_centre": ln["cost_centre_code"],
                "gl_code": ln["gl_code"],
            }
            for ln in lines
        ],
        "charges": [
            {"type": c["type"], "amount": _money(c["amount"]), "gst_rate": _money(c["gst_rate"])} for c in charges
        ],
        "match": [
            {
                "line_no": r["invoice_line_no"],
                "result": r["result"],
                "reason": r["reason_codes"],
                "reasons": list(r["reasons"] or ([r["reason_codes"]] if r["reason_codes"] else [])),
                "price_var": _money(r["price_var"]),
                "qty_var": None if r["qty_var"] is None else format_qty(r["qty_var"]),
                "variance_value": _money(r["variance_value"]),
                "rules": r["rules"],
                "detail": r["detail"],
                "resolution": r["resolution"],
                "basis": _match_basis(line_by_no[r["invoice_line_no"]], r, versions.get(r["tolerance_version"]))
                if r["invoice_line_no"] in line_by_no
                else None,
                "gst": invoices.gst_view(db, i, line_by_no[r["invoice_line_no"]])
                if r["invoice_line_no"] in line_by_no
                else None,
                "tolerance": None
                if r["tolerance_version"] is None
                else {"version": r["tolerance_version"], "effective_from": r["tolerance_from"].isoformat()},
            }
            for r in results
        ],
        "tolerance_version": i["tolerance_version"],
        "match_rules": i["match_rules"],
        "variance_accepted": _money(i["variance_accepted"]),
        "release": release,
        "pending_release": pending[0] if pending else None,
        "can_enter": can_anywhere(db, ctx.user_id, "invoice.book"),
        "can_act": can_work
        and i["status"] == "blocked"
        and i["payment_block"] != "duplicate"
        and not pending
        and not price_hold,
        "can_decide_price": may_decide_price(db, ctx.user_id, price_hold=price_hold, pending=bool(pending)),
        "ways_to_clear": _ways(db, i, release) if price_hold else [],
        "can_authorise": can_authorise,
        "can_approve": can_approve,
    }
    deadline = (detail["payment"] or {}).get("msme_deadline")
    detail["flags"] = invoice_flags(
        detail["match"],
        duplicate_of=i["duplicate_of"],
        suspect_of=i["suspect_of"],
        msme_deadline=date.fromisoformat(deadline) if deadline else None,
        status=i["status"],
        today=business_today(),
        warn_days=int(settings.number(db, "msme_warn_days", "7")),
        waiting_goods=bool((detail["block_why"] or {}).get("waiting")),
    )
    ordered = [
        None if (m["basis"] or {}).get("compared_taxable") is None else Decimal(m["basis"]["compared_taxable"])
        for m in detail["match"]
        if m["line_no"] is not None
    ]
    difference = order_difference(Decimal(str(i["taxable"])), ordered) if len(ordered) == len(lines) else None
    detail["order_difference"] = _money(difference)
    return detail


@router.get("/invoices/{no}/timeline")
def invoice_timeline(no: str, db: Db, ctx: Ctx) -> dict[str, list[dict[str, Any]]]:
    """The History tab: one line for each thing that happened to the invoice, oldest first."""
    if not invoices.can_read(db, ctx.user_id, no):
        raise refused(*INVOICES)
    return {"events": timeline.invoice_timeline(db, no)}


def _error(call: Callable[[], dict[str, Any]]) -> dict[str, Any]:
    try:
        return call()
    except invoices.InvoiceInputError as exc:
        raise HTTPException(422, str(exc)) from None
    except invoices.InvoiceError as exc:
        message = str(exc)
        if "does not exist" in message:
            raise HTTPException(404, message) from None
        first = ("segregation", "not your turn", "may not approve", "not linked", "this role")
        raise HTTPException(403 if message.startswith(first) else 409, message) from None


@router.post("/invoices")
def enter_invoice(
    payload: dict[str, Any], db: Db, ctx: Annotated[routing.TenantContext, Depends(require("invoice.book"))]
) -> dict[str, Any]:
    raw_lines = payload.get("lines")
    if not isinstance(raw_lines, list):
        raise HTTPException(422, "lines must be a list")
    kind = str(payload.get("kind") or "po")
    if kind not in ("po", "non_po"):
        raise HTTPException(422, "kind must be po or non_po")
    try:
        raw_documents = payload.get("documents") or []
        if not isinstance(raw_documents, list):
            raise ValueError("documents must be a list")
        documents = [
            {"id": int(doc["id"]), "kind": doc["kind"]}
            if isinstance(doc, dict)
            else {"id": int(str(doc)), "kind": "copy"}
            for doc in raw_documents
        ]
        data = invoices.InvoiceIn(
            supplier_code=str(payload["supplier_code"]),
            supplier_invoice_no=str(payload.get("number") or payload["supplier_invoice_no"]),
            invoice_date=_date(payload.get("date") or payload["invoice_date"], "date"),
            type=str(payload.get("type") or "invoice"),
            issuer=payload.get("issuer") or None,
            supplier_gstin=payload.get("supplier_gstin") or None,
            buyer_gstin=payload.get("buyer_gstin") or None,
            irn=payload.get("irn") or None,
            eway_bill_no=payload.get("eway_bill_no") or None,
            reverse_charge=None if payload.get("reverse_charge") is None else bool(payload["reverse_charge"]),
            ref_invoice_no=payload.get("ref_invoice_no") or None,
            channel=str(payload.get("channel") or "manual"),
            kind=kind,
            category_code=payload.get("category_code") or None,
            cost_centre_code=payload.get("cost_centre_code") or None,
            gl_code=payload.get("gl_code") or None,
            documents=documents,
            not_duplicate_reason=payload.get("not_duplicate_reason") or None,
            taxable=_num(payload["taxable"], "taxable") if payload.get("taxable") not in (None, "") else None,
            cgst=_num(payload["cgst"], "cgst") if payload.get("cgst") not in (None, "") else None,
            sgst=_num(payload["sgst"], "sgst") if payload.get("sgst") not in (None, "") else None,
            igst=_num(payload["igst"], "igst") if payload.get("igst") not in (None, "") else None,
            total=_num(payload["total"], "total") if payload.get("total") not in (None, "") else None,
            lines=[
                invoices.InvLine(
                    po_no=(str(raw["po_no"]) if raw.get("po_no") else None),
                    po_line_no=(int(raw["po_line_no"]) if raw.get("po_line_no") else None),
                    qty=_num(raw.get("qty"), "quantity"),
                    unit_price=_num(raw.get("unit_price"), "unit_price"),
                    discount=_num(raw.get("discount"), "discount", Decimal(0)),
                    gst_rate=_num(raw["gst_rate"], "gst_rate") if raw.get("gst_rate") not in (None, "") else None,
                    taxable=_num(raw["taxable"], "taxable") if raw.get("taxable") not in (None, "") else None,
                    cgst=_num(raw["cgst"], "cgst") if raw.get("cgst") not in (None, "") else None,
                    sgst=_num(raw["sgst"], "sgst") if raw.get("sgst") not in (None, "") else None,
                    igst=_num(raw["igst"], "igst") if raw.get("igst") not in (None, "") else None,
                    description=raw.get("description") or None,
                    hsn_sac=raw.get("hsn_sac") or None,
                    uom=raw.get("uom") or None,
                )
                for raw in raw_lines
            ],
            charges=[
                invoices.InvCharge(
                    str(c["type"]), _num(c.get("amount"), "amount"), _num(c.get("gst_rate"), "gst_rate", Decimal(0))
                )
                for c in payload.get("charges") or []
            ],
        )
    except (AttributeError, KeyError, TypeError, ValueError):
        raise HTTPException(
            422,
            "an invoice needs supplier_code, number, date and lines with qty and unit_price "
            "(an invoice line names po_no and po_line_no; a bill line does not)",
        ) from None

    def enter() -> dict[str, Any]:
        done = invoices.enter_invoice(db, data, ctx.user_id, as_of=business_today())
        return {
            "invoice": done.no,
            "status": done.status,
            "result": done.result,
            "reasons": done.reasons,
            "duplicate_of": done.duplicate_of,
            "kind": done.kind,
            "authoriser": done.authoriser,
        }

    return _error(enter)


def _decision(call: Callable[[], dict[str, Any]]) -> dict[str, Any]:
    try:
        return call()
    except invoices.InvoiceError as exc:
        message = str(exc)
        if "does not exist" in message:
            raise HTTPException(404, message) from None
        if message.startswith(("segregation", "it is not your turn", "this role", "this login")):
            raise HTTPException(403, message) from None
        raise HTTPException(409, message) from None


@router.post("/invoices/{no}/authorise")
def authorise(no: str, payload: dict[str, Any], db: Db, ctx: Ctx) -> dict[str, Any]:
    def go() -> dict[str, Any]:
        return non_po.authorise(
            db,
            ctx.slug,
            no,
            ctx.user_id,
            note=payload.get("note"),
            over_budget_reason=payload.get("over_budget_reason"),
        )

    return _decision(go)


@router.post("/invoices/{no}/approve")
def approve(no: str, payload: dict[str, Any], db: Db, ctx: Ctx) -> dict[str, Any]:
    """A bill's approval step (10.6), or a credit or debit note approved by a second person (12.7.1)."""

    def go() -> dict[str, Any]:
        kind = db.execute(text("select type from invoice where no = :n"), {"n": no}).scalar()
        if kind in ("credit_note", "debit_note"):
            if not can_anywhere(db, ctx.user_id, "invoice.approve"):
                raise refused("invoice.approve")
            from p2p.invoices import notes  # noqa: PLC0415 - notes builds on the invoice service

            return notes.approve(db, no, ctx.user_id)
        return non_po.approve(
            db,
            ctx.slug,
            no,
            ctx.user_id,
            note=payload.get("note"),
            over_budget_reason=payload.get("over_budget_reason"),
        )

    return _decision(go)


@router.post("/invoices/{no}/reject")
def reject(no: str, payload: dict[str, Any], db: Db, ctx: Ctx) -> dict[str, str]:
    reason = str(payload.get("reason") or "").strip()
    if not reason:
        raise HTTPException(422, "a reason is needed")

    def go() -> dict[str, Any]:
        non_po.reject(db, ctx.slug, no, ctx.user_id, reason)
        return {"status": "cancelled"}

    return _decision(go)


@router.post("/invoices/{no}/rematch")
def rematch(
    no: str, db: Db, ctx: Annotated[routing.TenantContext, Depends(require("invoice.match"))]
) -> dict[str, Any]:
    def again() -> dict[str, Any]:
        done = invoices.rematch_invoice(db, no, ctx.user_id)
        return {"invoice": done.no, "status": done.status, "result": done.result, "reasons": done.reasons}

    return _error(again)


@router.post("/invoices/{no}/release")
def release(
    no: str, payload: dict[str, Any], db: Db, ctx: Annotated[routing.TenantContext, Depends(require("invoice.match"))]
) -> dict[str, Any]:
    def ask() -> dict[str, Any]:
        pid = invoices.request_release(db, no, str(payload.get("reason") or ""), ctx.user_id, tenant=ctx.slug)
        p = (
            db.execute(
                text("select payload, status from proposal where id = :i"),
                {"i": pid},
            )
            .mappings()
            .one()
        )
        body = p["payload"] or {}
        return {
            "proposal_id": pid,
            "status": p["status"],
            "kind": body.get("kind"),
            "variance": body.get("variance"),
            "approver": body.get("approver"),
        }

    return _error(ask)


@router.post("/invoices/{no}/amend-po")
def amend_po(no: str, payload: dict[str, Any], db: Db, ctx: Ctx) -> dict[str, Any]:
    """Amend the order at the invoiced price or send it to the named approver."""

    def ask() -> dict[str, Any]:
        result = invoice_price.request_amendment(db, ctx.slug, no, ctx.user_id, str(payload.get("reason") or ""))
        if isinstance(result, dict):
            return {**result, "reason": result["decision"], "proposal_id": None, "approver": None}
        body = db.execute(text("select payload from proposal where id = :i"), {"i": result}).scalar_one() or {}
        return {
            "proposal_id": result,
            "status": "pending",
            "decision": body.get("decision"),
            "reason": body.get("decision"),
            "approver": body.get("approver"),
        }

    return _error(ask)


@router.post("/invoices/{no}/ask-supplier")
def ask_supplier(no: str, payload: dict[str, Any], db: Db, ctx: Ctx) -> dict[str, Any]:
    """Ask the supplier for a corrected invoice or a credit note; the invoice stays held with that reason."""
    return _error(lambda: invoice_price.ask_supplier(db, ctx.slug, no, ctx.user_id, str(payload.get("note") or "")))


@router.post("/invoices/{no}/price-decision")
def price_decision(no: str, payload: dict[str, Any], db: Db, ctx: Ctx) -> dict[str, Any]:
    """The buyer's decision on a price hold (owner 9 and 11 Dec): accept the invoiced price (a proposal the buyer the
    price rule names approves) or reject it (the supplier is asked for a credit note or a corrected invoice)."""
    decision = str(payload.get("decision") or "")
    reason = str(payload.get("reason") or "")
    if decision not in ("accept", "reject"):
        raise HTTPException(422, "decision is accept or reject")
    if not can_anywhere(db, ctx.user_id, "po.create"):
        raise refused("po.create")
    if decision == "reject":
        return _error(lambda: invoice_price.ask_supplier(db, ctx.slug, no, ctx.user_id, reason))

    def accept() -> dict[str, Any]:
        try:
            return releases.accept_price(db, ctx.slug, no, reason, ctx.user_id)
        except PermissionDenied as exc:
            db.rollback()
            raise HTTPException(403, str(exc)) from None

    return _error(accept)


@router.post("/invoices/{no}/query")
def send_query(no: str, payload: dict[str, Any], db: Db, ctx: Ctx) -> dict[str, Any]:
    """AP sends its edited query to the supplier: through the outbox, never from the agent (11.9.2)."""
    if not (can_anywhere(db, ctx.user_id, "invoice.match") or can_anywhere(db, ctx.user_id, "invoice.approve")):
        raise refused("invoice.match", "invoice.approve")
    subject = str(payload.get("subject") or "").strip()
    body = str(payload.get("body") or "").strip()
    if not subject or not body:
        raise HTTPException(422, "a subject and a body are needed")
    try:
        sent = invoice_exceptions.send_query(db, ctx.slug, no, subject, body, ctx.user_id)
    except invoices.InvoiceError as exc:
        raise HTTPException(404 if "does not exist" in str(exc) else 409, str(exc)) from None
    except invoice_exceptions.QueryError as exc:
        raise HTTPException(409, str(exc)) from None
    return sent


@router.post("/invoices/{no}/withdraw-approval")
def withdraw_approval(
    no: str, payload: dict[str, Any], db: Db, ctx: Annotated[routing.TenantContext, Depends(require("invoice.approve"))]
) -> dict[str, Any]:
    """Take an approved invoice back to review while it is not in a payment run (L3-53)."""

    def go() -> dict[str, Any]:
        invoices.withdraw_approval(db, no, str(payload.get("reason") or ""), ctx.user_id)
        return {"invoice": no, "status": "blocked"}

    return _error(go)


@router.post("/invoices/{no}/cancel")
def cancel(
    no: str, payload: dict[str, Any], db: Db, ctx: Annotated[routing.TenantContext, Depends(require("invoice.match"))]
) -> dict[str, Any]:
    def go() -> dict[str, Any]:
        invoices.cancel_invoice(db, no, str(payload.get("reason") or ""), ctx.user_id)
        return {"invoice": no, "status": "cancelled"}

    return _error(go)
