"""Releasing a blocked invoice: a proposal a person approves (rule 5, block 11).

A price variance is accepted only by the person the `price_variance` approval rule names for its value on the business
date, never by an order maker, the person who entered the invoice, the person who asked, a requester or the person who
received the goods. The rule is banded (owner decision 3 Dec): a band whose chain is `buyer` (with a percentage cap,
`max_pct`) is accepted by the order's buyer, who then holds the invoice approver duty and so never pays it; a band whose
chain is `amend`, or a variance above the cap, is not accepted on the invoice at all: the order is amended
(orders/invoice_price.py) or the supplier is asked for a corrected invoice or a credit note. Each decision is said in
words in the audit log (`invoice.variance_band`). A quantity or service hold is never released: a receipt, a service confirmation or a corrected
invoice clears it. A release that would put the invoiced quantity above what was accepted fails at execution, with the
reason, and the invoice stays as it was (DF-11, AT-05).
"""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.approvals import deputies
from p2p.approvals import rules as approval_rules
from p2p.approvals.workflow import name_of, org_code_of
from p2p.formulas import matching as rules
from p2p.formulas.calendar import business_today
from p2p.formulas.money import format_inr, format_qty
from p2p.invoices import service as invoices
from p2p.orders import workflow as po_workflow
from p2p.platform import audit, input_policy, notifications, permissions, proposals
from p2p.platform.sod import Actor, user

ACTION = "invoice.release_block"
D = Decimal


AMEND_WORDS = "amend the order or ask the supplier for a corrected invoice or credit note"
OPTIONS = ("amend_po", "ask_supplier")


@dataclass(frozen=True)
class Band:
    """Which band of the price variance rule decides this invoice, and why, in words."""

    kind: str  # buyer, people (the roles of the rule) or amend (not accepted on the invoice)
    variance: Decimal
    pct: Decimal
    words: str
    rule: approval_rules.ApprovalRule | None

    @property
    def rule_label(self) -> str | None:
        return f"{self.rule.code} v{self.rule.version}" if self.rule else None


def _pct(value: Decimal) -> str:
    return f"{value.quantize(D('0.1')).normalize():f}"


def variance_band(db: Session, no: str, on: date | None = None) -> Band | None:
    """The band of the price variance rule for the invoice's blocked price lines (None: no price block)."""
    rows = _price_lines(db, no)
    if not rows:
        return None
    variance = _variance(db, no)
    base = sum((D(r["order_price"]) * D(r["qty"]) for r in rows), D(0))
    pct = variance * 100 / base if base > 0 else D(0)
    orders = ", ".join(sorted({str(r["po_no"]) for r in rows}))
    head = f"Invoice price {_pct(pct)}% ({format_inr(variance)}) above {orders}"
    try:
        rule = approval_rules.find_rule(db, "price_variance", variance, on or business_today())
    except approval_rules.ApprovalRuleError:
        return Band("amend", variance, pct, f"{head}: no price variance rule covers it, so {AMEND_WORDS}.", None)
    label = f"rule {rule.code} v{rule.version}"
    band = approval_rules.band_words(rule.min_value, rule.max_value).lower()
    if rule.chain == approval_rules.AMEND:
        words = f"{head}: {band} cannot be accepted on the invoice, so {AMEND_WORDS} ({label})."
        return Band("amend", variance, pct, words, rule)
    if rule.max_pct is not None and pct > rule.max_pct:
        words = (
            f"{head}: more than the {_pct(rule.max_pct)}% that may be accepted on the invoice, so {AMEND_WORDS} "
            f"({label})."
        )
        return Band("amend", variance, pct, words, rule)
    within = f"within {_pct(rule.max_pct)}% and {band}" if rule.max_pct is not None else f"within {band}"
    if rule.chain == "buyer":
        tolerance = _tolerance_pct(db, no)
        above = f"above the {_pct(tolerance)}% tolerance and " if tolerance is not None else ""
        return Band("buyer", variance, pct, f"{head}: {above}{within}, so the Buyer decides ({label}).", rule)
    who = " then ".join(r.replace("_", " ") for r in rule.roles) or "a person"
    return Band("people", variance, pct, f"{head}: {within}, so the {who} decides ({label}).", rule)


def _tolerance_pct(db: Session, no: str) -> Decimal | None:
    inv = (
        db.execute(text("select tolerance_version, received_on from invoice where no = :n"), {"n": no})
        .mappings()
        .first()
    )
    if inv is None:
        return None
    value = invoices._tolerances(db, inv).value("price_pct")  # noqa: SLF001 - the version the invoice is judged under
    return D(value) if value is not None else None


def _buyer_step(db: Session, no: str, exclude: frozenset[str], on: date | None) -> approval_rules.Step:
    """The order's buyer accepts a variance in the buyer band; another buyer when that one may not (rule 7)."""
    po_no = _po_of(db, no)
    buyer = db.execute(text("select buyer from po where no = :n"), {"n": po_no}).scalar() if po_no else None
    if buyer and str(buyer) not in exclude:
        return approval_rules.Step("buyer", str(buyer))
    try:
        steps = approval_rules.resolve_chain(
            db, ("buyer",), requester=None, department=None, on_date=on or business_today(), exclude=exclude
        )
    except approval_rules.ApprovalRuleError:
        steps = []
    if not steps:
        raise invoices.InvoiceError("no buyer may accept this price: the buyer asked for, received or entered it")
    return steps[0]


def decider(
    db: Session, no: str, band: Band, entered_by: str | None, asker: int | None, on: date | None = None
) -> approval_rules.Step:
    """Who accepts the variance for its band, or why nobody may (the band says amend or ask the supplier)."""
    if band.kind == "amend":
        raise invoices.InvoiceError(band.words)
    if band.kind == "buyer":
        return _buyer_step(db, no, _refused_people(db, no, entered_by, asker, False), on)
    return price_approver(db, band.variance, exclude=_refused_people(db, no, entered_by, asker, True), on=on)


def record_band(db: Session, actor: Actor, no: str) -> Band | None:
    """Say in the audit log which band decides the invoice's price block and why (the decision trail shows it)."""
    band = variance_band(db, no)
    if band is not None:
        audit.record(
            db, actor, "invoice.variance_band", "invoice", no,
            after={"band": band.kind, "variance": str(band.variance), "pct": _pct(band.pct),
                   "options": list(OPTIONS) if band.kind == "amend" else []},
            reason=band.words, rule_version=band.rule_label,
        )  # fmt: skip
    return band


@dataclass(frozen=True)
class Requested:
    proposal_id: int
    kind: str  # price or other
    variance: Decimal
    approver: str | None


def _open_rows(db: Session, no: str) -> list[dict[str, Any]]:
    return [
        dict(r)
        for r in db.execute(
            text(
                "select invoice_line_no, reason_codes, reasons, variance_value from match_result "
                "where invoice_no = :n and result = 'blocked' and resolved_at is null order by invoice_line_no nulls first"
            ),
            {"n": no},
        ).mappings()
    ]


def _reasons(row: dict[str, Any]) -> list[str]:
    return list(row["reasons"] or ([row["reason_codes"]] if row["reason_codes"] else []))


def _open_qty_or_service(db: Session, no: str) -> bool:
    return any(r in (rules.QTY, rules.SERVICE) for row in _open_rows(db, no) for r in _reasons(row))


def _price_lines(db: Session, no: str) -> list[dict[str, Any]]:
    """The blocked price lines of the invoice, with the amounts the summary needs."""
    return [
        dict(r)
        for r in db.execute(
            text(
                "select m.invoice_line_no, coalesce(m.variance_value, 0) as variance_value, "
                "l.qty, l.unit_price, l.discount, l.description, l.po_no, l.po_line_no, pl.unit_price as order_price "
                "from match_result m join invoice_line l on l.invoice_no = m.invoice_no and l.line_no = m.invoice_line_no "
                "join po_line pl on pl.po_no = l.po_no and pl.line_no = l.po_line_no "
                "where m.invoice_no = :n and m.result = 'blocked' and m.resolved_at is null "
                "and :price = any(coalesce(m.reasons, array[m.reason_codes])) order by m.invoice_line_no"
            ),
            {"n": no, "price": rules.PRICE},
        ).mappings()
    ]


def _variance(db: Session, no: str) -> Decimal:
    rows = _price_lines(db, no)
    total = sum((D(r["variance_value"] or 0) for r in rows), D(0))
    if total == 0:  # rows written before the variance column: work it out from the line
        total = sum(
            (
                ((D(r["unit_price"]) - D(r["discount"]) - D(r["order_price"])) * D(r["qty"])).quantize(D("0.01"))
                for r in rows
            ),
            D(0),
        )
    return total.quantize(D("0.01"))


def _po_of(db: Session, no: str) -> str | None:
    return db.execute(
        text("select po_no from invoice_line where invoice_no = :n order by line_no limit 1"), {"n": no}
    ).scalar()


def _refused_people(
    db: Session, no: str, entered_by: str | None, asker: int | None, price_only: bool
) -> frozenset[str]:
    """The people who may never approve this release (11.5.3), as organisation codes where there is one."""
    people: set[str] = set()
    entered = int(entered_by) if entered_by and entered_by.isdigit() else None
    for login in (entered, asker):
        code = org_code_of(db, login) if login is not None else None
        if code:
            people.add(code)
    requester = {
        str(r[0])
        for r in db.execute(
            text(
                "select distinct r.requester from invoice_line il join po_line pl on pl.po_no = il.po_no "
                "and pl.line_no = il.po_line_no join request r on r.no = pl.request_no where il.invoice_no = :n "
                "and r.requester is not null "
                "union select distinct r.on_behalf_of from invoice_line il join po_line pl on pl.po_no = il.po_no "
                "and pl.line_no = il.po_line_no join request r on r.no = pl.request_no "
                "where il.invoice_no = :n and r.on_behalf_of is not null"
            ),
            {"n": no},
        )
        if r[0]
    }
    people |= {c for c in requester if c}
    people |= {
        str(r[0])
        for r in db.execute(
            text(
                "select distinct g.received_by from invoice_line il join gr_line gl on gl.po_no = il.po_no "
                "and gl.po_line_no = il.po_line_no join goods_receipt g on g.no = gl.gr_no where il.invoice_no = :n"
            ),
            {"n": no},
        )
    }
    if price_only:
        po_no = _po_of(db, no)
        if po_no:
            po = dict(db.execute(text("select * from po where no = :n"), {"n": po_no}).mappings().one())
            people |= set(po_workflow.makers(db, po))
    return frozenset(people)


def price_approver(
    db: Session, value: Decimal, *, exclude: frozenset[str], on: date | None = None
) -> approval_rules.Step:
    """The first person the price variance rule names for this value, excluding the people who may not decide it."""
    try:
        rule = approval_rules.find_rule(db, "price_variance", value, on or business_today())
    except approval_rules.ApprovalRuleError:
        rule = None
    steps: list[approval_rules.Step] = []
    if rule is not None:
        try:
            steps = approval_rules.resolve_chain(
                db, rule.roles, requester=None, department=None, on_date=on or business_today(), exclude=exclude
            )
        except approval_rules.ApprovalRuleError:
            steps = []
    if not steps:
        raise invoices.InvoiceError(
            "the price variance rule names nobody who may accept this price; the rule has to name someone else"
        )
    return steps[0]


def _person(db: Session, code: str | None) -> tuple[str, str] | None:
    if not code:
        return None
    row = db.execute(text("select name, designation from org_user where code = :c"), {"c": code}).first()
    return (str(row[0]), str(row[1] or "approver")) if row else None


def role_of(db: Session, code: str) -> str:
    """A person's designation, in words (an approver when the organisation has none)."""
    person = _person(db, code)
    return person[1] if person else "approver"


def release_view(db: Session, no: str) -> dict[str, Any]:
    """What the invoice screen says about releasing it: allowed, why not, which kind, the variance and who decides."""
    inv = (
        db.execute(text("select status, payment_block, entered_by from invoice where no = :n"), {"n": no})
        .mappings()
        .first()
    )
    if inv is None:
        return {"allowed": False, "why_not": "It does not exist", "kind": None, "variance": None, "approver_name": None}
    if inv["status"] != "blocked":
        return {
            "allowed": False,
            "why_not": f"It is {inv['status']}, not blocked",
            "kind": None,
            "variance": None,
            "approver_name": None,
        }
    if inv["payment_block"] == "duplicate":
        return {
            "allowed": False,
            "why_not": "A duplicate is never paid",
            "kind": None,
            "variance": None,
            "approver_name": None,
        }
    reasons = [r for row in _open_rows(db, no) for r in _reasons(row)]
    if rules.QTY in reasons or rules.SERVICE in reasons:
        return {
            "allowed": False,
            "why_not": "Waits for the goods (or the service confirmation); it is matched again by itself",
            "kind": None,
            "variance": None,
            "approver_name": None,
        }
    if rules.PRICE in reasons:
        band = variance_band(db, no)
        variance = band.variance if band else _variance(db, no)
        said = {"band": band.kind if band else None, "decision": band.words if band else None,
                "rule": band.rule_label if band else None}  # fmt: skip
        try:
            if band is None:
                raise invoices.InvoiceError("the price lines could not be read")
            step = decider(db, no, band, inv["entered_by"], 0)
        except invoices.InvoiceError as exc:
            return {
                "allowed": False,
                "why_not": str(exc),
                "kind": "price",
                "variance": str(variance),
                "approver_name": None,
                "options": list(OPTIONS) if band and band.kind == "amend" else [],
                **said,
            }
        person = _person(db, step.approver)
        return {
            "allowed": True,
            "why_not": None,
            "kind": "price",
            "variance": str(variance),
            "approver_name": person[0] if person else name_of(db, step.approver),
            "approver": step.approver,
            "role": "Buyer" if band.kind == "buyer" else person[1] if person else None,
            "options": [],
            **said,
        }
    return {"allowed": True, "why_not": None, "kind": "other", "variance": None, "approver_name": None}


def _summary(db: Session, no: str, reason: str, price: list[dict[str, Any]], variance: Decimal) -> str:
    if price:
        first = price[0]
        invoice_price = D(first["unit_price"]) - D(first["discount"])
        return (
            f"Accept the price variance of {format_inr(variance)} on {no} ({first['description']}: "
            f"{format_inr(invoice_price)} against {format_inr(first['order_price'])} on {first['po_no']}) and pay it. "
            f"Reason: {reason}"
        )
    reasons = [r for row in _open_rows(db, no) for r in _reasons(row)]
    words = ", ".join(sorted({_reason_word(r) for r in reasons})) or "the block"
    return f"Pay {no} despite the block ({words}). Reason: {reason}"


def _reason_word(reason: str) -> str:
    return {
        rules.GST: "GST differs from the order",
        rules.ARITH: "the invoice does not add up",
        rules.IRN: "no IRN",
        rules.GSTIN: "the GSTIN does not match",
        rules.GSTIN_MISSING: "GSTIN missing",
        rules.TAX: "GST is not allowed",
        rules.TAX_HEAD: "the tax heads do not match",
    }.get(reason, reason.replace("_", " "))


def request_release(db: Session, no: str, reason: str, user_id: int, *, tenant: str | None = None) -> int:
    """Ask for a blocked invoice to be paid anyway. Nothing is paid until the right person approves (rule 5)."""
    inv = (
        db.execute(
            text(
                "select status, total, payment_block, block_reason, supplier_code, entered_by from invoice where no = :n"
            ),
            {"n": no},
        )
        .mappings()
        .first()
    )
    if inv is None:
        raise invoices.InvoiceError(f"{no} does not exist")
    if inv["status"] != "blocked":
        raise invoices.InvoiceError(f"{no} is {inv['status']}, not blocked")
    if inv["payment_block"] == "duplicate":
        raise invoices.InvoiceError("a duplicate is never paid")
    pending = db.execute(
        text(
            "select 1 from proposal where action = 'invoice.release_block' and status = 'pending' and payload->>'invoice' = :n"
        ),
        {"n": no},
    ).first()
    if pending:
        raise invoices.InvoiceError("a release for this invoice is already waiting for approval")
    if db.execute(text("select kind from invoice where no = :n"), {"n": no}).scalar() == "non_po":
        raise invoices.InvoiceError(
            "a bill without an order is never released by a proposal: correct it and match it again, or cancel it"
        )
    reasons = [r for row in _open_rows(db, no) for r in _reasons(row)]
    if rules.QTY in reasons or rules.SERVICE in reasons:
        raise invoices.InvoiceError(
            "a quantity or service hold is cleared by a goods receipt, a service confirmation or a corrected invoice; "
            "it is never released"
        )
    price = _price_lines(db, no)
    variance = _variance(db, no) if price else D(0)
    payload: dict[str, Any] = {"invoice": no, "reason": reason.strip(), "asked_by": str(user_id)}
    if tenant:
        payload["tenant"] = tenant
    band = variance_band(db, no) if price else None
    if price and band is not None:
        step = decider(db, no, band, inv["entered_by"], user_id)
        payload.update(
            {
                "kind": "price",
                "approver": step.approver,
                "delegate": step.delegate,
                "variance": str(variance),
                "lines": [int(r["invoice_line_no"]) for r in price],
                "band": band.kind,
                "rule": band.rule_label,
                "decision": band.words,
            }
        )
    else:
        payload.update({"kind": "other"})
    try:
        input_policy.load(db).release_reason(reason)
    except ValueError as exc:
        raise invoices.InvoiceInputError(str(exc)) from None
    summary = _summary(db, no, reason.strip(), price, variance)
    try:
        pid = proposals.propose(
            db,
            user(user_id),
            action=ACTION,
            summary=summary,
            payload=payload,
            # the buyer band is the buyer's to accept (owner decision 3 Dec); every other release is an invoice approver's
            required_permission="po.create" if band is not None and band.kind == "buyer" else "invoice.approve",
            risk="medium",
            value=variance if price else None,
        )
    except Exception as exc:  # the unique open-release index: another asker won the race
        db.rollback()
        if "ux_proposal_open_release" in str(exc) or "duplicate key" in str(exc):
            raise invoices.InvoiceError("a release for this invoice is already waiting for approval") from None
        raise
    if price and tenant:
        who = notifications.login_of(db, tenant, step.delegate or step.approver)
        if who:
            notifications.notify(
                db,
                tenant,
                who,
                "price_variance",
                f"Accept a price variance on {no}: {format_inr(variance)}",
                summary,
                link="#/decisions",
            )
    return pid


HOLD_ROUTING = Actor("service", "invoice-hold-routing")


def accept_price(db: Session, tenant: str, no: str, reason: str, user_id: int) -> dict[str, Any]:
    """The buyer accepts the invoiced price of a price hold (owner 9 and 11 Dec: every supplier price change is the
    buyer's, any size). It stays a proposal (rule 5): the price hold itself proposes the acceptance, and the buyer the
    price rule names decides it as that proposal's approver, with every re-check of the release. When the rule names
    someone else, the buyer asks and the proposal waits for that person."""
    if not permissions.can_anywhere(db, user_id, "po.create"):
        raise permissions.PermissionDenied("only a buyer decides on a price above the order")
    why = (reason or "").strip()
    if not why:
        raise invoices.InvoiceInputError("a reason is needed to accept a price")
    inv = db.execute(text("select status, entered_by from invoice where no = :n"), {"n": no}).mappings().first()
    if inv is None:
        raise invoices.InvoiceError(f"{no} does not exist")
    band = variance_band(db, no)
    if inv["status"] != "blocked" or band is None:
        raise invoices.InvoiceError(f"{no} is not held for its price")
    if _open_qty_or_service(db, no):
        raise invoices.InvoiceError(f"{no} also waits for goods or a service confirmation; accept its price after that")
    step = decider(db, no, band, inv["entered_by"], None)
    me = org_code_of(db, user_id)
    standing_for = deputies.stands_in_for(db, user_id, cover=deputies.APPROVALS, on=business_today())
    if me != step.approver and step.approver not in standing_for:
        pid = request_release(db, no, why, user_id, tenant=tenant)
        return {"invoice": no, "proposal_id": pid, "status": "pending", "approver": name_of(db, step.approver)}
    if db.execute(
        text("select 1 from proposal where action = :a and status = 'pending' and payload->>'invoice' = :n"),
        {"a": ACTION, "n": no},
    ).first():
        raise invoices.InvoiceError("a release for this invoice is already waiting for approval")
    lines = _price_lines(db, no)
    variance = _variance(db, no)
    pid = proposals.propose(
        db, HOLD_ROUTING, action=ACTION, summary=_summary(db, no, why, lines, variance),
        payload={"invoice": no, "reason": why, "tenant": tenant, "kind": "price", "approver": step.approver,
                 "delegate": step.delegate, "variance": str(variance),
                 "lines": [int(r["invoice_line_no"]) for r in lines], "band": band.kind, "rule": band.rule_label,
                 "decision": band.words, "opened_on_decision_of": str(user_id)},
        required_permission="po.create" if band.kind == "buyer" else "invoice.approve", risk="medium", value=variance,
    )  # fmt: skip
    audit.record(
        db, user(user_id), "invoice.price_decision", "invoice", no,
        after={"decision": "accept", "proposal": pid, "band": band.kind, "variance": str(variance)}, reason=why,
    )  # fmt: skip
    db.commit()
    proposals.approve(db, pid, user_id, note=why)
    status, execution, result = db.execute(
        text("select i.status, p.execution, p.result from invoice i, proposal p where i.no = :n and p.id = :p"),
        {"n": no, "p": pid},
    ).one()
    if execution != "ok":
        raise invoices.InvoiceError(str((result or {}).get("error") or "the price could not be accepted"))
    return {"invoice": no, "proposal_id": pid, "status": status, "approver": name_of(db, step.approver)}


def _receipt_person(db: Session, no: str, user_id: int) -> bool:
    """Whether this login received (or inspected) the goods on any line of the invoice (rule 7)."""
    me = org_code_of(db, user_id)
    return bool(
        me
        and db.execute(
            text(
                "select 1 from invoice_line il join gr_line gl on gl.po_no = il.po_no and gl.po_line_no = il.po_line_no "
                "join goods_receipt g on g.no = gl.gr_no where il.invoice_no = :n "
                "and (g.received_by = :me or g.inspected_by = :me) limit 1"
            ),
            {"n": no, "me": me},
        ).first()
    )


def _price_authority(
    db: Session, payload: dict[str, Any], user_id: int, me: str | None, entered_by: str | None
) -> Band | None:
    """Return the current band when it supplies the authority for this decision."""
    if me:
        named = payload.get("approver")
        if me == named:
            return None
        today = business_today()
        standing_for = deputies.stands_in_for(db, user_id, cover=deputies.APPROVALS, on=today)
        if named in standing_for:
            if payload.get("band") == "buyer":
                _refuse_order_maker(db, str(payload["invoice"]), me)
            return None
        no = str(payload["invoice"])
        band = variance_band(db, no, today)
        if band is not None:
            proposed = payload.get("variance")
            if proposed is not None and D(str(proposed)) != band.variance:
                raise permissions.PermissionDenied("the matched price variance changed; ask for a new release")
            asker = str(payload.get("asked_by") or "")
            step = decider(db, no, band, entered_by, int(asker) if asker.isdigit() else None, today)
            if me == step.approver or step.approver in standing_for:
                if (band.kind == "buyer") != (payload.get("band") == "buyer"):
                    need = "po.create" if band.kind == "buyer" else "invoice.approve"
                    if not permissions.can_anywhere(db, user_id, need):
                        raise permissions.PermissionDenied(f"the current price variance rule requires `{need}`")
                if payload.get("band") == "buyer" and (band.kind != "buyer" or me != step.approver):
                    _refuse_order_maker(db, no, me)
                return band
    raise permissions.PermissionDenied(
        "only the named price variance approver, their active deputy, or the approver under the current rule may accept this price"
    )


def _refuse_order_maker(db: Session, no: str, me: str | None) -> None:
    if not me:
        return
    for (po_no,) in db.execute(text("select distinct po_no from invoice_line where invoice_no = :n"), {"n": no}):
        po = dict(db.execute(text("select * from po where no = :n"), {"n": po_no}).mappings().one())
        if me in po_workflow.makers(db, po):
            raise permissions.PermissionDenied(
                "segregation of duties: a person who made the order cannot accept its price variance"
            )


@proposals.guard(ACTION)
def check_decider(db: Session, payload: dict[str, Any], actor: Actor) -> None:
    """Who may never approve this release (11.5.3): a refused person leaves the proposal waiting."""
    if actor.kind != "user":
        raise permissions.PermissionDenied("only a person approves a release")
    no = str(payload["invoice"])
    inv = db.execute(text("select entered_by from invoice where no = :n"), {"n": no}).first()
    if inv is None:
        raise invoices.InvoiceError(f"{no} does not exist")
    if (inv[0] or "") == actor.id:
        raise permissions.PermissionDenied(
            "segregation of duties: the person who entered the invoice cannot release its block"
        )
    asker = str(payload.get("asked_by") or "")
    if asker and asker == actor.id:
        raise permissions.PermissionDenied(
            "segregation of duties: the person who asked for the release cannot also approve it"
        )
    me = org_code_of(db, int(actor.id))
    if db.execute(
        text(
            "select 1 from invoice_line il join po_line pl on pl.po_no = il.po_no and pl.line_no = il.po_line_no "
            "left join request r on r.no = pl.request_no where il.invoice_no = :n and (:me in (r.requester, r.on_behalf_of) "
            "or exists (select 1 from service_entry e where e.po_no = il.po_no and e.po_line_no = il.po_line_no "
            "and e.accepted_by = :me)) limit 1"
        ),
        {"n": no, "me": me},
    ).first():
        raise permissions.PermissionDenied(
            "segregation of duties: the person who asked for or confirmed what is invoiced cannot also approve the invoice"
        )
    if _receipt_person(db, no, int(actor.id)):
        raise permissions.PermissionDenied(
            "segregation of duties: the person who received or inspected the goods cannot also approve the invoice"
        )
    if payload.get("kind") == "price":
        if payload.get("band") != "buyer":
            _refuse_order_maker(db, no, me)
        _price_authority(db, payload, int(actor.id), me, inv[0])


def decision_refusal(db: Session, payload: dict[str, Any], user_id: int) -> str | None:
    try:
        check_decider(db, payload, user(user_id))
    except (permissions.PermissionDenied, invoices.InvoiceError) as exc:
        return str(exc)
    return None


def _took_goods(db: Session, po_no: str, line_no: int, no: str) -> str | None:
    return db.execute(
        text(
            "select i.no from invoice_line l join invoice i on i.no = l.invoice_no "
            "where l.po_no = :p and l.po_line_no = :l and i.no <> :n and i.type = 'invoice' "
            "and i.status = any(:st) order by i.received_on desc, i.no desc limit 1"
        ),
        {"p": po_no, "l": line_no, "n": no, "st": list(invoices.BOOKED)},
    ).scalar()


@proposals.executor(ACTION)
def _release(db: Session, payload: dict[str, Any], actor: Actor) -> dict[str, Any]:
    """Re-check under the invoice and order-line locks, then release (DF-11). The caller commits the effect."""
    no, reason = str(payload["invoice"]), str(payload.get("reason") or "")
    inv = db.execute(text("select * from invoice where no = :n for update"), {"n": no}).mappings().first()
    if inv is None or inv["status"] != "blocked":
        raise invoices.InvoiceError(f"{no} is no longer blocked")
    invoices.lock_lines(
        db,
        [
            (r[0], r[1])
            for r in db.execute(text("select po_no, po_line_no from invoice_line where invoice_no = :n"), {"n": no})
        ],
    )
    open_reasons = {r for row in _open_rows(db, no) for r in _reasons(row)}
    if rules.QTY in open_reasons or rules.SERVICE in open_reasons:
        raise invoices.InvoiceError(
            f"{no} can no longer be released: a quantity or service hold is cleared only by a receipt, "
            "a service confirmation or a corrected invoice"
        )
    price_lines = {int(r) for r in payload.get("lines") or []}
    for ln in db.execute(
        text(
            "select line_no, po_no, po_line_no, qty, unit_price, discount, description from invoice_line "
            "where invoice_no = :n order by line_no"
        ),
        {"n": no},
    ).mappings():
        available = invoices._available(db, ln["po_no"], ln["po_line_no"], D(
            db.execute(
                text("select received_qty from po_line where po_no = :p and line_no = :l"),
                {"p": ln["po_no"], "l": ln["po_line_no"]},
            ).scalar_one()
        ), no)  # fmt: skip
        if D(ln["qty"]) > available:
            other = _took_goods(db, ln["po_no"], ln["po_line_no"], no)
            detail = f" ({other} took the goods since)" if other else ""
            raise invoices.InvoiceError(
                f"{no} can no longer be released: line {ln['line_no']} (order line {ln['po_line_no']}): "
                f"{format_qty(D(ln['qty']) - available)} more than can be invoiced{detail}; match it again"
            )
    variance = D(payload.get("variance") or 0) if payload.get("kind") == "price" else D(0)
    band = (
        _price_authority(db, payload, int(actor.id), org_code_of(db, int(actor.id)), inv["entered_by"])
        if payload.get("kind") == "price"
        else None
    )
    db.execute(
        text(
            "update invoice set status = 'approved', payment_block = 'none', block_reason = null, "
            "variance_accepted = :v, match_rules = 2 where no = :n"
        ),
        {"v": variance, "n": no},
    )
    db.execute(text("update invoice set approved_by = :a where no = :n"), {"a": actor.id, "n": no})
    rows = db.execute(
        text(
            "update match_result set resolved_by = :u, resolved_at = now(), resolution = :r, "
            "resolution_kind = case when invoice_line_no = any(:price) then 'price_accepted' else 'released' end "
            "where invoice_no = :n and result = 'blocked' and resolved_at is null returning invoice_line_no"
        ),
        {"u": actor.id, "r": reason, "n": no, "price": list(price_lines) or [-1]},
    ).all()
    from p2p.invoices import payment  # noqa: PLC0415 - payment builds on this module

    payment.book_invoice(db, no)
    invoices._refresh_invoiced(
        db,
        [
            (r[0], r[1])
            for r in db.execute(text("select po_no, po_line_no from invoice_line where invoice_no = :n"), {"n": no})
        ],
    )
    audit.record(
        db, actor, "invoice.release_block", "invoice", no, before={"status": "blocked"},
        after={"status": "approved", "lines": [r[0] for r in rows]}, reason=reason,
    )  # fmt: skip
    if variance > 0:
        audit.record(
            db, actor, "invoice.variance_accepted", "invoice", no,
            after={"variance": str(variance), "lines": sorted(price_lines),
                   "band": band.kind if band else payload.get("band")},
            reason=band.words if band else payload.get("decision"),
            rule_version=band.rule_label if band else payload.get("rule") or "VAR-01 v1",
        )  # fmt: skip
    return {"invoice": no, "status": "approved", "variance": str(variance)}


@proposals.after_execution(ACTION)
def _after(
    db: Session, proposal: proposals.ProposalRef, execution: str, result: dict[str, Any] | None, actor: Actor
) -> None:
    """Tell the asker what happened: approved, or why it could not be released (11.5.6). A released invoice's hold
    task closes at once, so the invoice is back in Finance's work without waiting for the nightly check."""
    tenant = _tenant(db, proposal)
    if tenant is None:
        return
    if execution == "ok":
        from p2p.invoices import hold_tasks  # noqa: PLC0415 - the hold routing builds on the release

        db.commit()  # the execution is recorded before the routing check, which commits or rolls back on its own
        hold_tasks.after_match(db, tenant, str(proposal.payload.get("invoice")))
    if proposal.proposed_by_type != "user":
        return
    no = str(proposal.payload.get("invoice"))
    who = name_of(db, _actor_code(db, int(actor.id))) if str(actor.id).isdigit() else "someone"
    if execution == "ok":
        title = f"{no} was released by {who}"
    else:
        why = (result or {}).get("error", "the re-check failed")
        title = f"{no} could not be released: {why}"
    notifications.notify(db, tenant, int(proposal.proposed_by_id), "invoice_release", title)


@proposals.rejected(ACTION)
def _rejected(db: Session, proposal: proposals.ProposalRef, actor: Actor, reason: str) -> None:
    """Tell the asker a release was rejected, and why."""
    if proposal.proposed_by_type != "user":
        return
    tenant = _tenant(db, proposal)
    if tenant is None:
        return
    no = str(proposal.payload.get("invoice"))
    notifications.notify(db, tenant, int(proposal.proposed_by_id), "invoice_release", f"{no} was rejected: {reason}")


def _actor_code(db: Session, user_id: int) -> str | None:
    return org_code_of(db, user_id)


def _tenant(db: Session, proposal: proposals.ProposalRef) -> str | None:
    slug = proposal.payload.get("tenant")
    if slug:
        return str(slug)
    slug = db.info.get("slug") if hasattr(db, "info") else None
    return str(slug) if slug else None
