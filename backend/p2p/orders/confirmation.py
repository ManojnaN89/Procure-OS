"""Record authenticated supplier answers and route changes to the buyer or purchase manager.

Eligible delivery or price amendments share one successor version. A quantity commitment records the supplier's
promise while keeping the ordered quantity. Buyer and purchase-manager decisions continue through the PO workflow.
"""

import json
import logging
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.agents import autopilot
from p2p.approvals import rules as approval_rules
from p2p.approvals.workflow import name_of, org_code_of
from p2p.formulas import deliveries, po_versions
from p2p.formulas import material as material_rules
from p2p.formulas import supplier_changes as judge
from p2p.formulas.calendar import IST, business_now, business_today
from p2p.formulas.money import format_inr, format_qty, round_money
from p2p.invoices import tolerances
from p2p.orders import approved_versions, autopilot_followup, changes, dispatch, supplier_links
from p2p.orders import workflow as po_workflow
from p2p.platform import audit, notifications, permissions, proposals, reference, tasks
from p2p.platform.sod import Actor, user
from p2p.platform.supplier_portal_auth import PortalContext
from p2p.requests import supply_dates
from p2p.sourcing import price_history

log = logging.getLogger(__name__)
KINDS = ("date", "qty", "price", "decline")
ANSWERABLE = ("sent", "acknowledged", "part_received")
PRICE_ACTION = "po.supplier_price"


class ConfirmationError(Exception):
    def __init__(self, message: str, status: int = 422) -> None:
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class Proposed:
    """One change the supplier asks for: a new delivery date, quantity or unit price on a line, or a decline."""

    kind: str
    line_no: int | None = None
    new_value: str | None = None


def supplier_actor(code: str) -> Actor:
    return Actor("service", f"supplier-link:{code}")


def _setting_tolerance(db: Session, key: str, default: str) -> Decimal:
    """The company's limit on the day the buyer decides, from the tolerance version in force then."""
    return tolerances.in_force(db, business_today()).decimal(key, default)


def price_tolerance(db: Session) -> Decimal:
    return _setting_tolerance(db, "supplier_price_pct", "2")


def _buyer_login(db: Session, tenant: str, po: dict[str, Any]) -> int:
    """The order's buyer, else the first person with the Buyer role."""
    login = notifications.login_of(db, tenant, po["buyer"])
    if login:
        return login
    found = db.execute(text("select user_id from user_profile where role = 'Buyer' order by user_id limit 1")).scalar()
    return int(found or db.execute(text("select min(user_id) from user_profile")).scalar() or 0)


def _order(db: Session, po_no: str, *, lock: bool = False) -> dict[str, Any]:
    row = (
        db.execute(
            text("select * from po where no = :n for update" if lock else "select * from po where no = :n"),
            {"n": po_no},
        )
        .mappings()
        .first()
    )
    if row is None:
        raise ConfirmationError(f"{po_no} does not exist", 404)
    return dict(row)


def _old_value(kind: str, line: dict[str, Any]) -> str:
    if kind == "date":
        when = line["promised_date"] or line["need_by"]
        return when.isoformat() if when else ""
    if kind == "qty":
        return str(Decimal(line["qty"]).normalize())
    return str(Decimal(line["unit_price"]).normalize())


def _parse(kind: str, value: str | None, line_no: int | None) -> str:
    """The new value in its stored form; refused if it is not a date, or a number above zero."""
    where = f"line {line_no}: " if line_no else ""
    if not value or not str(value).strip():
        raise ConfirmationError(f"{where}a new {'date' if kind == 'date' else kind} is needed")
    if kind == "date":
        try:
            return date.fromisoformat(str(value).strip()).isoformat()
        except ValueError:
            raise ConfirmationError(f"{where}the date must be like 2026-12-06") from None
    try:
        number = Decimal(str(value).strip().replace(",", ""))
    except InvalidOperation:
        raise ConfirmationError(f"{where}the {kind} must be a number") from None
    if not number.is_finite() or number <= 0:
        raise ConfirmationError(f"{where}the {'quantity' if kind == 'qty' else 'price'} must be more than zero")
    return str(number)


def propose(
    db: Session,
    tenant: str,
    po_no: str,
    asked: list[Proposed],
    *,
    source: str,
    reason: str | None,
    actor: Actor,
    email_id: int | None = None,
    task_id: int | None = None,
    on: date | None = None,
    commit: bool = True,
) -> list[int]:
    """Record what the supplier asks for and route it without changing the order. Return the change IDs."""
    po = _order(db, po_no, lock=True)
    if po["status"] not in ANSWERABLE:
        db.rollback()
        raise ConfirmationError(
            f"{po_no} is {po['status']}: a change can be asked for only while it is with the supplier"
        )
    if not asked:
        db.rollback()
        raise ConfirmationError("nothing was asked for")
    lines = {
        r["line_no"]: dict(r)
        for r in db.execute(
            text("select * from po_line where po_no = :n and status in ('open', 'part_received')"), {"n": po_no}
        ).mappings()
    }
    rows: list[dict[str, Any]] = []
    rule = tolerances.in_force(db, on or business_today())
    for item in asked:
        if item.kind not in KINDS:
            db.rollback()
            raise ConfirmationError(f"'{item.kind}' is not a change that can be asked for")
        if item.kind == "decline":
            rows.append({"kind": "decline", "line": None, "old": po["status"], "new": "declined", "within": None})
            continue
        line = lines.get(item.line_no or -1)
        if line is None:
            db.rollback()
            raise ConfirmationError(f"line {item.line_no} is not an open line of {po_no}")
        try:
            new = _parse(item.kind, item.new_value, item.line_no)
        except ConfirmationError:
            db.rollback()
            raise
        old = _old_value(item.kind, line)
        if new == old or (item.kind != "date" and Decimal(new) == Decimal(old)):
            db.rollback()
            raise ConfirmationError(f"line {item.line_no}: the {item.kind} asked for is the one on the order")
        within, base = None, None
        if item.kind == "price":  # judged from the first approved price, so small rises add up (DF-08)
            first = approved_versions.base_price(db, po_no, int(line["line_no"]))
            base = f"{(first if first is not None else Decimal(old)).normalize():f}"
            category = db.execute(
                text("select category_code from item where code = :item"), {"item": line["item_code"]}
            ).scalar()
            within = judge.judge_price(
                Decimal(base), Decimal(new), rule.decimal("supplier_price_pct", "2", category)
            ).ok
        rows.append({"kind": item.kind, "line": item.line_no, "old": old, "new": new, "within": within, "base": base})
    manager_only = all(r["kind"] == "price" and r["within"] is False for r in rows)
    if task_id is None and not manager_only:
        declining = any(r["kind"] == "decline" for r in rows)
        what = "cannot supply" if declining else "asks for a change to"
        task_id = _change_task(
            db, tenant, po_no, actor,
            kind="supplier_declined" if declining else "supplier_change",
            title=f"{_supplier_name(db, po['supplier_code'])} {what} {po_no}: accept or reject",
            assignee=_buyer_login(db, tenant, po), payload={"source": source},
        )  # fmt: skip
    ids: list[int] = []
    for r in rows:
        ids.append(
            int(
                db.execute(
                    text(
                        "insert into po_change (po_no, po_line_no, kind, old_value, new_value, reason, source, email_id, "
                        "within_tolerance, task_id, base_value, po_version) values (:p, :l, :k, :o, :n, :r, :s, :e, :w, "
                        ":t, :b, :v) returning id"
                    ),
                    {
                        "p": po_no, "l": r["line"], "k": r["kind"], "o": r["old"], "n": r["new"],
                        "r": (reason or "").strip()[:500] or None, "s": source, "e": email_id, "w": r["within"], "t": task_id,
                        "b": r.get("base"), "v": po["version"],
                    },
                ).scalar_one()
            )
        )  # fmt: skip
    group_task = task_id
    for change_id, row in zip(ids, rows, strict=True):
        if row["kind"] == "price" and row["within"] is False:
            try:
                referral = _refer_price(db, tenant, _change(db, change_id), actor, reason, on=on or business_today())
            except ConfirmationError as exc:
                # Keep the supplier's answer available if nobody in the rule can approve this order.
                group_task = group_task or _change_task(
                    db, tenant, po_no, actor, kind="supplier_change",
                    title=f"Review the price approval rule for {po_no}",
                    assignee=_buyer_login(db, tenant, po), payload={"source": source, "reason": str(exc)},
                )  # fmt: skip
                continue
            if group_task is None:
                group_task = referral["task_id"]
    if manager_only and task_id is None and group_task is not None:
        db.execute(
            text("update po_change set task_id = :t where id = any(:ids)"),
            {"t": group_task, "ids": ids},
        )
    audit.record(
        db, actor, "po.change_proposed", "po", po_no,
        after={
            "changes": [{"id": i, **r} for i, r in zip(ids, rows, strict=True)], "source": source,
            "po_version": po["version"],
        },
        reason=reason,
    )  # fmt: skip
    if commit:
        db.commit()
    return ids


def _change_task(
    db: Session, tenant: str, po_no: str, actor: Actor, *,
    kind: str, title: str, assignee: int, payload: dict[str, Any],
) -> int:  # fmt: skip
    with Session(db.connection(), join_transaction_mode="create_savepoint") as task_db:
        return tasks.create_task(
            task_db, tenant, kind=kind, title=title[:200], assignee=assignee,
            sla_hours=24, payload={"po_no": po_no, **payload}, actor=actor,
        )  # fmt: skip


def _supplier_name(db: Session, code: str) -> str:
    return str(
        db.execute(text("select coalesce(trade_name, legal_name) from supplier where code = :c"), {"c": code}).scalar()
        or code
    )


def _pegged_need(db: Session, line: dict[str, Any], *, requested: date | None, qty: Decimal | None) -> str | None:
    rows = db.execute(
        text("""
        select m.mr_no, m.need_by, m.location_code
        from po_line_source s join material_request_buy b
          on b.request_no = s.request_no and b.request_line_no = s.request_line_no
        join material_request_line m on m.id = b.mr_line_id
        where s.po_no = :p and s.po_line_no = :l and m.status = 'open' order by m.need_by
    """),
        {"p": line["po_no"], "l": line["line_no"]},
    ).all()
    for mr, need_by, location in rows:
        if qty is not None and qty < line["qty"]:
            return f"The offered quantity may leave {mr} short."
        if requested is not None:
            latest = material_rules.latest_arrival(
                need_by,
                supply_dates.buffer_days(db),
                reference.calendar_for_location(db, location),
            )
            if requested > latest:
                return f"The offered date is after {mr} needs the goods."
    return None


def _answer_changes(
    db: Session,
    po: dict[str, Any],
    answer: dict[str, Any],
    on: date,
) -> tuple[list[Proposed], list[str], dict[int, date], dict[int, Decimal], list[dict[str, Any]], int]:
    kind = answer.get("kind")
    if kind not in ("accept", "decline", "change"):
        raise ConfirmationError("Choose accept, decline, or change.")
    reason = answer.get("reason")
    if reason is not None and (not isinstance(reason, str) or len(reason) > 500):
        raise ConfirmationError("Enter a reason of at most 500 characters.")
    changes_in, dates_in = answer.get("changes", []), answer.get("promised_dates", [])
    if (
        not isinstance(changes_in, list)
        or not isinstance(dates_in, list)
        or any(not isinstance(r, dict) for r in [*changes_in, *dates_in])
    ):
        raise ConfirmationError("Enter a list of changes and promised dates.")
    if kind == "decline" and (changes_in or dates_in):
        raise ConfirmationError("A decline cannot include line changes.")
    if kind == "decline":
        if not str(answer.get("reason") or "").strip():
            raise ConfirmationError("Please say why the order cannot be supplied.")
        return [Proposed("decline")], [], {}, {}, [], 0
    lines = {
        int(r["line_no"]): dict(r)
        for r in db.execute(
            text(
                "select l.*, i.category_code from po_line l left join item i on i.code = l.item_code "
                "where l.po_no = :p and l.status in ('open', 'part_received')"
            ),
            {"p": po["no"]},
        ).mappings()
    }
    asks = [
        *changes_in,
        *[{"line_no": r.get("line_no"), "kind": "date", "value": r.get("date")} for r in dates_in],
    ]
    if kind == "change" and not asks:
        raise ConfirmationError("Enter a change for at least one line.")
    rule = tolerances.in_force(db, on)
    calendar, place = dispatch.ship_to_calendar(db, po["no"])
    baseline = approved_versions.baseline(db, po["no"])
    planned = {line.line_no: line.need_by for line in baseline.lines} if baseline else {}
    pending: list[Proposed] = []
    reasons: list[str] = []
    dates: dict[int, date] = {}
    quantities: dict[int, Decimal] = {}
    prices: list[dict[str, Any]] = []
    seen: set[tuple[int, str]] = set()
    for ask in asks:
        line_no, change_kind = ask.get("line_no"), ask.get("kind")
        if type(line_no) is not int or line_no not in lines or change_kind not in ("date", "qty", "price"):
            raise ConfirmationError("Select an open order line and a date, quantity, or price change.")
        if (line_no, change_kind) in seen:
            raise ConfirmationError(f"Line {line_no} has the same change twice.")
        seen.add((line_no, change_kind))
        raw = ask.get("value")
        if change_kind != "date" and not isinstance(raw, str):
            raise ConfirmationError("Enter quantities and unit prices as decimal strings.")
        value = _parse(change_kind, str(raw) if raw is not None else None, line_no)
        line = lines[line_no]
        current = _old_value(change_kind, line)
        if current == value or (change_kind != "date" and Decimal(current) == Decimal(value)):
            continue
        item = Proposed(change_kind, line_no, value)
        category = line["category_code"]
        why = None
        if change_kind == "date":
            day = date.fromisoformat(value)
            validity = deliveries.check_promised(line_no, None, day, 0, on, calendar, place)
            if validity:
                raise ConfirmationError(validity)
            cap = int(rule.decimal("supplier_date_days", "3", category))
            original = (planned.get(line_no) or line["need_by"]) if line["need_by"] else None
            approved_check = judge.judge_date(original, day, cap)
            current_check = judge.judge_date(line["promised_date"] or line["need_by"], day, cap)
            if not approved_check.ok:
                why = approved_check.detail
            elif not current_check.ok:
                why = current_check.detail
            else:
                why = _pegged_need(db, line, requested=day, qty=None)
            if not why:
                dates[line_no] = day
        elif change_kind == "qty":
            qty = Decimal(value)
            if qty > Decimal("99999999999999.9999") or qty != qty.quantize(Decimal("0.0001")):
                raise ConfirmationError(f"Line {line_no} exceeds the supported quantity precision.")
            qty_check = judge.judge_quantity(
                Decimal(line["qty"]), qty, rule.decimal("supplier_change_pct", "5", category)
            )
            why = _pegged_need(db, line, requested=None, qty=qty) if qty_check.ok else qty_check.detail
            if not why:
                quantities[line_no] = qty
        else:
            price = Decimal(value)
            if price > Decimal("99999999999999.9999") or price != price.quantize(Decimal("0.0001")):
                raise ConfirmationError(f"Line {line_no} exceeds the supported unit price precision.")
            first = approved_versions.base_price(db, po["no"], line_no) or Decimal(current)
            price_check = judge.judge_price(first, price, rule.decimal("supplier_price_pct", "2", category))
            if price_check.ok and line["item_code"]:
                # The amended order itself is not evidence of a price paid before it was issued.
                prior_day = min(on, po["created_at"].astimezone(IST).date() - timedelta(days=1))
                last = price_history.last_paid_at(db, line["item_code"], po["ship_to_location"], line["uom"], prior_day)
                if last is not None:
                    prices.append(
                        {
                            "line_no": line_no,
                            "baseline_unit_price": last.price,
                            "proposed_unit_price": price,
                            "baseline_source": last.po_no,
                            "current_taxable": Decimal(line["taxable"]),
                            "qty": line["qty"],
                        }
                    )
                else:
                    why = "A prior paid price is required to accept a price amendment automatically."
            else:
                why = (
                    price_check.detail if not price_check.ok else "A prior paid price is required to check this price."
                )
        if why:
            pending.append(item)
            reasons.append(why)
    return pending, reasons, dates, quantities, prices, rule.version


def supplier_answer(
    db: Session,
    tenant: str,
    po_no: str,
    version: int,
    *,
    principal: dict[str, str],
    source: str,
    source_ref: str,
    answer: dict[str, Any],
    now: datetime,
    detail: dispatch.AckDetail | None = None,
    link_token: str | None = None,
    code: str | None = None,
    portal: PortalContext | None = None,
) -> dict[str, Any]:
    """Record an answer with channel proof. The offline replay adapter supplies its own fixture identity."""
    if principal.get("channel") != source:
        raise ConfirmationError("A verified supplier identity is required.", 403)
    if source == "link" and link_token:
        link = supplier_links.read(link_token)
        if (link.tenant, link.po_no, link.supplier_code) != (tenant, po_no, principal.get("supplier_code")):
            raise ConfirmationError("The order was not found.", 404)
        return answer_authenticated_link(db, tenant, link, answer, code, version=version, now=now)[0]
    if (
        source == "portal"
        and portal is not None
        and (portal.tenant, portal.supplier) == (tenant, principal.get("supplier_code"))
        and db.connection() is portal.db.connection()
    ):
        principal = {"supplier_code": portal.supplier, "channel": "portal", "auth_ref": str(portal.session_id)}
        detail = dispatch.AckDetail(address=portal.email, sender_auth={"source": "portal"})
    elif source != "replay":
        raise ConfirmationError("A verified supplier identity is required.", 403)
    return _supplier_answer(
        db,
        tenant,
        po_no,
        version,
        principal=principal,
        source=source,
        source_ref=source_ref,
        answer=answer,
        now=now,
        detail=detail,
    )


def _supplier_answer(
    db: Session,
    tenant: str,
    po_no: str,
    version: int,
    *,
    principal: dict[str, str],
    source: str,
    source_ref: str,
    answer: dict[str, Any],
    now: datetime,
    detail: dispatch.AckDetail | None = None,
    recorded_link: bool = False,
) -> dict[str, Any]:
    if (
        source not in {"link", "mail", "portal", "replay"}
        or principal.get("channel") != source
        or not (principal.get("auth_ref") and source_ref)
    ):
        raise ConfirmationError("A verified supplier identity is required.", 403)
    po = _order(db, po_no, lock=True)
    if principal.get("supplier_code") != po["supplier_code"]:
        raise ConfirmationError("The order was not found.", 404)
    identity = {"po": po_no, "version": version, "source": source, "ref": source_ref}
    prior = db.execute(
        text("""
        select result from autopilot_supplier_answer
        where po_no = :po and po_version = :version and source = :source and source_ref = :ref
    """),
        identity,
    ).scalar()
    if prior is not None:
        return dict(prior)
    if recorded_link:
        raise supplier_links.LinkError("this link has already been used: it works once")
    if source == "mail" and answer.get("kind") == "accept":
        raise ConfirmationError("The supplier must accept from the signed link or portal.", 403)
    if version != po["version"]:
        raise ConfirmationError("The order has changed. Use the current version.", 409)
    if po["status"] not in ANSWERABLE:
        raise ConfirmationError("The order is no longer waiting for a supplier answer.", 409)

    if source == "portal":
        _current_supplier_answer(db, po_no, version, po["supplier_code"])
        if not db.execute(
            text("select sent_at from po_version where po_no = :n and version = :v"),
            {"n": po_no, "v": version},
        ).scalar():
            raise ConfirmationError("The current sent version has changed", 409)

    on = now.astimezone(IST).date()
    pending, reasons, dates, quantities, prices, rule_version = _answer_changes(db, po, answer, on)
    actor = supplier_actor(po["supplier_code"])
    batch = [
        *[Proposed("date", n, str(d)) for n, d in dates.items()],
        *[Proposed("qty", n, str(q)) for n, q in quantities.items()],
        *[Proposed("price", p["line_no"], str(p["proposed_unit_price"])) for p in prices],
    ]
    if source == "mail" and (dates or prices):
        pending.extend(batch)
        reasons.append("The supplier must confirm binding changes from the signed link or portal.")
        batch = []
    decision = None
    if batch and not pending:
        taxable = Decimal(po["taxable"])
        for price in prices:
            taxable += round_money(price["qty"] * price["proposed_unit_price"]) - price["current_taxable"]
        facts: dict[str, Any] = {"authenticated": True, "tolerance_version": rule_version}
        if prices:
            facts.update(po_taxable=taxable, price=prices)
        decision = autopilot_followup.gate(
            db,
            tenant,
            "supplier.change",
            po,
            now=now,
            attempt_key=f"answer:{po_no}:{version}:{source}:{source_ref}",
            facts=facts,
        )
        if not decision["allowed"]:
            reasons.append(str(decision["reason"]))
        elif prices:
            policy = autopilot.policy_in_force(db, on)
            if taxable > policy.autopilot_limit:
                reasons.append("The amended order exceeds the Autopilot limit.")
            elif any(
                not judge.judge_price(p["baseline_unit_price"], p["proposed_unit_price"], policy.price_check_pct).ok
                for p in prices
            ):
                reasons.append("The proposed price exceeds the allowed rise over the last paid price.")
        if reasons:
            pending.extend(batch)
    elif pending:
        pending.extend(batch)

    successor = version
    change_ids: list[int] = []
    task_id = None
    acknowledge = False
    if pending:
        price_check_task = decision.get("task_id") if decision and decision.get("reason_code") == "price_jump" else None
        change_ids = propose(
            db,
            tenant,
            po_no,
            pending,
            source="email" if source == "mail" else "link",
            reason=answer.get("reason"),
            actor=actor,
            task_id=price_check_task,
            on=on,
            commit=False,
        )
        task_id = db.execute(text("select task_id from po_change where id = :id"), {"id": change_ids[0]}).scalar()
        if answer["kind"] == "decline":
            status = "declined"
        elif all(_change(db, change_id)["status"] == "waiting_approval" for change_id in change_ids):
            status = "to_purchase_manager"
        else:
            status = "to_buyer"
    else:
        if dates or prices:
            successor = _amend(db, po, dates, prices, actor)
        for n, qty in quantities.items():
            db.execute(
                text("""
                insert into po_commitment (po_no, po_line_no, promised_qty, note, po_version, source)
                values (:po, :line, :qty, :reason, :version, 'agent_qty')
            """),
                {"po": po_no, "line": n, "qty": qty, "reason": answer.get("reason"), "version": successor},
            )
        acknowledge = (answer["kind"] == "accept" or successor != version) and (
            po["status"] == "sent" or (successor != version and po["status"] == "acknowledged")
        )
        status = "commitment_recorded" if quantities else "accepted"
    result = {
        "po_no": po_no,
        "version": successor,
        "status": status,
        "acknowledged_version": (
            successor if acknowledge else po["acknowledged_version"] if successor == version else None
        ),
        "change_ids": change_ids,
        "task_id": task_id,
        "reasons": reasons,
    }
    db.execute(
        text("""
        insert into autopilot_supplier_answer (po_no, po_version, source, source_ref, result)
        values (:po, :version, :source, :ref, cast(:result as jsonb))
    """),
        {**identity, "result": json.dumps(result)},
    )
    audit.record(
        db,
        actor,
        "po.supplier_answer",
        "po",
        po_no,
        after={
            **result,
            "source": source,
            "source_ref": source_ref,
            "tolerance_version": rule_version,
            "autopilot_log_id": decision.get("log_id") if decision else None,
            "quantities": {str(n): str(q) for n, q in quantities.items()} if not pending else {},
        },
        reason=answer.get("reason"),
    )
    if acknowledge:
        autopilot_followup.cancel_ack_mail(db, po_no, successor)
        try:
            dispatch.acknowledge(
                db,
                po_no,
                actor,
                version=successor,
                via="email" if source == "mail" else "link",
                promised=dates,
                today=on,
                note=answer.get("reason"),
                tenant=tenant,
                detail=detail,
            )
        except dispatch.DispatchError as exc:
            db.rollback()
            raise ConfirmationError(str(exc), exc.status) from None
    db.commit()
    if successor != version:
        changes.mail_version(
            db,
            tenant,
            po,
            successor,
            "Supplier commitments accepted under Autopilot policy",
            supplier_asked=acknowledge or po["status"] == "part_received",
        )
        changes.tell_people(
            db,
            tenant,
            po_no,
            f"Supplier commitments updated for {po_no}",
            f"The supplier's commitments are recorded in version {successor}.",
            buyer=po["buyer"],
        )
    return result


def _amend(
    db: Session,
    po: dict[str, Any],
    dates: dict[int, date],
    prices: list[dict[str, Any]],
    actor: Actor,
) -> int:
    po_no, old = po["no"], int(po["version"])
    why = "Supplier commitments accepted under Autopilot policy"
    price_by_line = {p["line_no"]: p["proposed_unit_price"] for p in prices}
    need_by: dict[int, date | None] = dict(
        db.execute(
            text("select line_no, need_by from po_line where po_no = :p and line_no = any(:lines)"),
            {"p": po_no, "lines": sorted(dates)},
        )
        .tuples()
        .all()
    )
    edits = [
        changes.LineChange(n, need_by=need_by.get(n), promised_date=dates.get(n), unit_price=price_by_line.get(n))
        for n in sorted(set(dates) | set(price_by_line))
    ]
    made = changes._revise(db, {**po, "touchless": False}, 0, why, edits, None, True, None)
    successor = int(made["version"])
    db.execute(
        text("""
        update po_revision set changed_by = :actor where po_no = :p and version = :version
    """),
        {"actor": actor.identity, "p": po_no, "version": successor},
    )
    db.execute(
        text("""
        update po set status = 'sent' where no = :p and status = 'acknowledged'
    """),
        {"p": po_no},
    )
    autopilot_followup.close_delivery_tasks(db, po_no, successor)
    audit.record(
        db,
        actor,
        "po.supplier_amendment",
        "po",
        po_no,
        before={"version": old},
        after={"version": successor, "dates": {str(n): d for n, d in dates.items()}, "prices": prices},
    )
    return successor


def _current_supplier_answer(db: Session, po_no: str, version: int, supplier_code: str) -> None:
    """Serialize answers from a signed link and the portal against the same sent version."""
    po = _order(db, po_no, lock=True)
    if po["supplier_code"] != supplier_code:
        raise dispatch.DispatchError("Resource not found", 404)
    if po["version"] != version or po["status"] != "sent":
        raise dispatch.DispatchError("The current sent version has changed")
    if db.execute(
        text(
            "select 1 from po_change where po_no = :n and po_version = :v "
            "and status in ('proposed', 'waiting_approval')"
        ),
        {"n": po_no, "v": version},
    ).first():
        raise dispatch.DispatchError("An answer to this version is already with the buyer")


# ---- the supplier's answer from the link -------------------------------------------------------------


def answer_authenticated_link(
    db: Session,
    tenant: str,
    link: supplier_links.Link,
    answer: dict[str, Any],
    code: str | None,
    *,
    version: int | None = None,
    now: datetime | None = None,
) -> tuple[dict[str, Any], bool]:
    if link.tenant != tenant:
        raise ConfirmationError("The order was not found.", 404)
    _order(db, link.po_no, lock=True)
    row = supplier_links.verify_answer(db, link, code, version=version)
    replayed = row["used_at"] is not None
    if not replayed:
        supplier_links.use(db, link, str(answer.get("kind", "")))
    try:
        result = _supplier_answer(
            db,
            tenant,
            link.po_no,
            int(row["po_version"]),
            source="link",
            source_ref=str(link.id),
            principal={"supplier_code": link.supplier_code, "channel": "link", "auth_ref": str(row["code_id"])},
            answer=answer,
            now=now or business_now(),
            detail=dispatch.AckDetail(address=row["address"], link_id=link.id, code_id=row["code_id"]),
            recorded_link=replayed,
        )
    except (ConfirmationError, supplier_links.LinkError):
        db.rollback()
        raise
    if not replayed and result["status"] == "accepted":
        _tell_buyer(db, tenant, link.po_no, f"{link.po_no} was accepted by the supplier", "")
    return result, replayed


def accept_by_link(
    db: Session,
    tenant: str,
    link: supplier_links.Link,
    dates: dict[int, date | None] | None,
    note: str | None,
    code: str | None,
) -> tuple[str | None, list[str]]:
    """The supplier accepts the order from its link with the code sent to the link's address, and a date per line (none
    given: the line's date). Returns a dispatch link and any date warnings, or no link if the buyer must review it."""
    row = supplier_links.verify(db, link, code)
    try:
        _current_supplier_answer(db, link.po_no, int(row["po_version"]), link.supplier_code)
        if dates:
            answer = {
                "kind": "accept",
                "promised_dates": [{"line_no": n, "date": d} for n, d in dates.items() if d is not None],
            }
            po = _order(db, link.po_no)
            pending, _, accepted, _, _, _ = _answer_changes(db, po, answer, business_today())
            if pending:
                supplier_links.use(db, link, "change")
                propose(
                    db, tenant, link.po_no,
                    [*pending, *[Proposed("date", n, str(d)) for n, d in accepted.items()]],
                    source="link", reason=note, actor=supplier_actor(link.supplier_code),
                )  # fmt: skip
                return None, []
        supplier_links.use(db, link, "accept")
        warnings = dispatch.acknowledge(
            db,
            link.po_no,
            supplier_actor(link.supplier_code),
            version=int(row["po_version"]),  # the version this link was mailed with (the check made sure it is current)
            via="link",
            promised=dates,
            note=(note or "").strip()[:500] or "accepted by link",
            tenant=tenant,
            detail=dispatch.AckDetail(address=row["address"], link_id=link.id, code_id=row["code_id"]),
        )
    except dispatch.DispatchError as exc:
        db.rollback()
        raise ConfirmationError(str(exc)) from None
    except ConfirmationError:
        db.rollback()
        raise
    token = supplier_links.issue(db, tenant, link.po_no, "dispatch")
    db.commit()
    po = _order(db, link.po_no)
    changes.tell_supplier(
        db, po, f"Purchase order {link.po_no}: thank you for accepting",
        f"Thank you for accepting order {link.po_no}. When you ship, please record what you sent (quantities, vehicle or "
        f"LR/AWB number) here, so that our store expects it:\n{supplier_links.url(token)}",
    )  # fmt: skip
    later = f"Later than ordered: {'; '.join(warnings)}." if warnings else ""
    _tell_buyer(db, tenant, link.po_no, f"{link.po_no} was accepted by the supplier", later)
    return token, warnings


def answer_by_link(
    db: Session, tenant: str, link: supplier_links.Link, asked: list[Proposed], reason: str | None, code: str | None
) -> list[int]:
    """The supplier declines or asks for changes from its link, with the code sent to the link's address: proposed
    changes for the buyer. A wrong code or a change refused writes nothing and leaves the code open."""
    if any(a.kind == "decline" for a in asked) and not (reason or "").strip():
        raise ConfirmationError("please say why the order cannot be supplied")
    row = supplier_links.verify(db, link, code)
    try:
        _current_supplier_answer(db, link.po_no, int(row["po_version"]), link.supplier_code)
    except dispatch.DispatchError as exc:
        db.rollback()
        raise ConfirmationError(str(exc)) from None
    supplier_links.use(db, link, "decline" if any(a.kind == "decline" for a in asked) else "change")
    with Session(db.connection(), join_transaction_mode="create_savepoint") as domain:
        ids = propose(
            domain, tenant, link.po_no, asked, source="link", reason=reason, actor=supplier_actor(link.supplier_code)
        )
    db.commit()
    return ids


def _tell_buyer(db: Session, tenant: str, po_no: str, title: str, body: str) -> None:
    po = _order(db, po_no)
    notifications.notify(
        db, tenant, _buyer_login(db, tenant, po), "order", title, body, link=f"#/purchase-orders/{po_no}", email=False
    )


# ---- the buyer's decision ----------------------------------------------------------------------------


def _change(db: Session, change_id: int) -> dict[str, Any]:
    row = db.execute(text("select * from po_change where id = :i for update"), {"i": change_id}).mappings().first()
    if row is None:
        raise ConfirmationError(f"change {change_id} does not exist")
    return dict(row)


def _describe(ch: dict[str, Any], db: Session) -> str:
    if ch["kind"] == "decline":
        return "the supplier cannot supply the order"
    line = f"line {ch['po_line_no']}"
    if ch["kind"] == "date":
        return f"{line}: delivery date {_day(ch['old_value'])} to {_day(ch['new_value'])}"
    if ch["kind"] == "qty":
        return f"{line}: quantity {format_qty(Decimal(ch['old_value']))} to {format_qty(Decimal(ch['new_value']))}"
    return f"{line}: price {format_inr(Decimal(ch['old_value']))} to {format_inr(Decimal(ch['new_value']))}"


def _day(value: str | None) -> str:
    return f"{date.fromisoformat(value):%d %b %Y}" if value else "none"


def decide(
    db: Session, tenant: str, change_id: int, user_id: int, *, accept: bool, note: str | None = None
) -> dict[str, Any]:
    """A buyer accepts or rejects a proposed change; for a price above the tolerance, the person the price variance rule
    names (the purchase manager) does, through the proposal the buyer's acceptance made."""
    ch = _change(db, change_id)
    if ch["status"] == "waiting_approval":
        db.rollback()
        return _decide_price(db, tenant, ch, user_id, accept=accept, note=note)
    if ch["status"] != "proposed":
        db.rollback()
        raise ConfirmationError(f"this change is already {ch['status'].replace('_', ' ')}")
    if not permissions.can_anywhere(db, user_id, "po.create"):
        db.rollback()
        raise permissions.PermissionDenied("only a buyer decides a supplier's change")
    _refuse_stale(db, ch, user_id)
    if not accept:
        why = (note or "").strip()
        if not why:
            db.rollback()
            raise ConfirmationError("a reason is needed to reject a change")
        return _reject(db, tenant, ch, user_id, why)
    if ch["kind"] == "price" and (not ch["within_tolerance"] or _maker_raises_price(db, ch, user_id)):
        return _ask_for_price_approval(db, tenant, ch, user_id, note)
    if ch["kind"] == "decline":
        return _accept_decline(db, tenant, ch, user_id, note)
    return _apply(db, tenant, ch, user_id, note)


def stale_since(db: Session, ch: dict[str, Any]) -> int | None:
    """The order's version, when it has changed since the supplier asked other than by changes of the same answer
    (OP-11); None while the change still answers the order as it stands."""
    now = int(db.execute(text("select version from po where no = :n"), {"n": ch["po_no"]}).scalar_one())
    asked_on = ch["po_version"]
    if asked_on is None or int(asked_on) == now:
        return None
    siblings = {
        int(v)
        for (v,) in db.execute(
            text("select version_made from po_change where task_id = :t and version_made is not null"),
            {"t": ch["task_id"]},
        )
    } if ch["task_id"] else set()  # fmt: skip
    return None if set(range(int(asked_on) + 1, now + 1)) <= siblings else now


def _refuse_stale(db: Session, ch: dict[str, Any], user_id: int) -> None:
    """A change asked on terms that no longer stand cannot be decided: it becomes stale; the supplier holds the current
    version's link already."""
    now = stale_since(db, ch)
    if now is None:
        return
    why = (
        f"the order changed since the supplier asked (version {ch['po_version']}, now version {now}): "
        "ask the supplier again"
    )
    audit.record(
        db, user(user_id), "po.change_stale", "po", ch["po_no"],
        after={"change": ch["id"], "po_version": ch["po_version"], "now": now}, reason=why,
    )  # fmt: skip
    _finish(db, ch, "stale", user_id, why, None)
    raise ConfirmationError(why)


def _finish(db: Session, ch: dict[str, Any], status: str, user_id: int, note: str | None, version: int | None) -> None:
    db.execute(
        text(
            "update po_change set status = :s, decided_by = :u, decided_at = now(), decision_note = :n, "
            "version_made = :v where id = :i"
        ),
        {"s": status, "u": str(user_id), "n": note, "v": version, "i": ch["id"]},
    )
    db.commit()
    if ch["proposal_id"]:
        for task_id in (
            db.execute(
                text("select id from task where kind = 'supplier_price_change' and payload ->> 'proposal_id' = :p"),
                {"p": str(ch["proposal_id"])},
            )
            .scalars()
            .all()
        ):
            if task_id != ch["task_id"]:
                tasks.complete_task(db, int(task_id), user_id)
    if ch["task_id"]:
        left = db.execute(
            text("select count(*) from po_change where task_id = :t and status in ('proposed', 'waiting_approval')"),
            {"t": ch["task_id"]},
        ).scalar_one()
        if not left:
            tasks.complete_task(db, int(ch["task_id"]), user_id)


def _reject(db: Session, tenant: str, ch: dict[str, Any], user_id: int, why: str) -> dict[str, Any]:
    po = _order(db, ch["po_no"])
    audit.record(
        db, user(user_id), "po.change_rejected", "po", ch["po_no"],
        after={"change": ch["id"], "kind": ch["kind"], "from": ch["old_value"], "to": ch["new_value"]}, reason=why,
    )  # fmt: skip
    _finish(db, ch, "rejected", user_id, why, None)
    again = ""
    contact = changes.supplier_contact(db, po["supplier_code"])
    if dispatch.waiting_ack(po) and contact:  # not acknowledged at its version: a fresh link to answer it as it stands
        token = supplier_links.issue(db, tenant, ch["po_no"], "respond", sent_to=contact[0])
        db.commit()
        again = (
            "\n\nPlease accept the order as it stands, or tell us what you can do, here (the link works once and asks "
            f"for a code we email to you):\n{supplier_links.url(token)}"
        )
    told = changes.tell_supplier(
        db, po, f"Purchase order {ch['po_no']}: change not accepted",
        f"We cannot accept the change you asked for on order {ch['po_no']} ({_describe(ch, db)}). Reason: {why}\n"
        f"The order stands as placed.{again}",
        po_version=int(po["version"]),
    )  # fmt: skip
    return {"status": "rejected", "supplier_told": told}


def _apply(db: Session, tenant: str, ch: dict[str, Any], user_id: int, note: str | None) -> dict[str, Any]:
    """Make the new version of the order, then tell the requester and the buyer."""
    line = int(ch["po_line_no"])
    new = ch["new_value"]
    if ch["kind"] == "date":
        change = changes.LineChange(line, need_by=date.fromisoformat(new), promised_date=date.fromisoformat(new))
    elif ch["kind"] == "qty":
        change = changes.LineChange(line, qty=Decimal(new))
    else:
        change = changes.LineChange(line, unit_price=Decimal(new))
    what = _describe(ch, db)
    try:
        made = changes.revise(
            db, tenant, ch["po_no"], user_id, f"The supplier asked for it: {what}" + (f". {note}" if note else ""),
            [change], approved_change=ch["kind"] == "price", supplier_asked=True, change_id=int(ch["id"]),
        )  # fmt: skip
    except changes.ChangeError as exc:
        db.rollback()
        raise ConfirmationError(str(exc)) from None
    audit.record(
        db, user(user_id), "po.change_accepted", "po", ch["po_no"],
        after={"change": ch["id"], "kind": ch["kind"], "from": ch["old_value"], "to": new, "version": made["version"]},
        reason=note,
    )  # fmt: skip
    _finish(db, _change(db, int(ch["id"])), "accepted", user_id, note, int(made["version"]))
    _acknowledge_answer(db, tenant, ch, user_id)
    po = _order(db, ch["po_no"])
    changes.tell_people(
        db, tenant, ch["po_no"], f"Order {ch['po_no']} changed (version {made['version']})",
        f"The supplier asked for a change and it was accepted: {what}.", buyer=po["buyer"],
    )  # fmt: skip
    return {"status": "accepted", "version": made["version"], "supplier_told": made["supplier_told"]}


def _acknowledge_answer(db: Session, tenant: str, ch: dict[str, Any], user_id: int) -> None:
    """The supplier asked for exactly these changes instead of accepting: when every change of its answer is accepted
    and the last version they made carried its approval, that version is acknowledged, by the person who decided
    (OP-10). A material version goes back to approval and is sent again for the supplier to accept."""
    answer = [
        dict(r)
        for r in db.execute(
            text("select id, status, version_made from po_change where task_id = :t order by id"
                 if ch["task_id"] else "select id, status, version_made from po_change where id = :i"),
            {"t": ch["task_id"], "i": ch["id"]},
        ).mappings()
    ]  # fmt: skip
    if any(r["status"] != "accepted" or r["version_made"] is None for r in answer):
        return
    last = max(int(r["version_made"]) for r in answer)
    po = _order(db, ch["po_no"])
    if int(po["version"]) != last or not dispatch.waiting_ack(po):
        return
    try:
        dispatch.acknowledge(
            db, ch["po_no"], user(user_id), version=last, via="app", promised=None, tenant=tenant,
            note="the supplier's changes were accepted: " + "; ".join(
                _describe(_change(db, int(r["id"])), db) for r in answer
            ),
            detail=dispatch.AckDetail(change_ids=tuple(int(r["id"]) for r in answer)),
        )  # fmt: skip
    except dispatch.DispatchError as exc:
        db.rollback()
        log.info("the answer to %s was not recorded as its acknowledgement: %s", ch["po_no"], exc)


# ---- a price above the tolerance: the purchase manager ----------------------------------------------


def _maker_raises_price(db: Session, ch: dict[str, Any], user_id: int) -> bool:
    """A price rise accepted by one of the order's makers is never theirs to accept, even within tolerance (C1)."""
    if Decimal(ch["new_value"]) <= Decimal(ch["old_value"]):
        return False
    return org_code_of(db, user_id) in po_workflow.makers(db, _order(db, ch["po_no"]))


def _price_approver(db: Session, po_no: str, value: Decimal, on: date) -> approval_rules.Step:
    """The first person the price variance rule names, never one of the order's makers."""
    rule = approval_rules.find_rule(db, "price_variance", value, on)
    never = po_workflow.makers(db, _order(db, po_no))
    try:
        steps = approval_rules.resolve_chain(db, rule.roles, requester=None, department=None, on_date=on, exclude=never)
    except approval_rules.ApprovalRuleError:
        raise ConfirmationError(
            "everyone the price variance rule names made this order, so none of them may accept its price; "
            "the rule has to name someone else"
        ) from None
    if not steps:
        raise ConfirmationError("the price variance rule names nobody to accept a price rise")
    return steps[0]


def _ask_for_price_approval(
    db: Session, tenant: str, ch: dict[str, Any], user_id: int, note: str | None
) -> dict[str, Any]:
    result = _refer_price(db, tenant, ch, user(user_id), note, on=business_today())
    db.commit()
    return result


def _refer_price(
    db: Session, tenant: str, ch: dict[str, Any], actor: Actor, note: str | None, *, on: date
) -> dict[str, Any]:
    qty = db.execute(
        text("select qty from po_line where po_no = :p and line_no = :l"), {"p": ch["po_no"], "l": ch["po_line_no"]}
    ).scalar_one()
    # the whole rise from the first approved price, so the approver's limit sees all of it (DF-08)
    base = Decimal(ch["base_value"] or ch["old_value"])
    rise = ((Decimal(ch["new_value"]) - base) * Decimal(qty)).quantize(Decimal("0.01"), ROUND_HALF_UP)
    try:
        step = _price_approver(db, ch["po_no"], rise, on)
    except approval_rules.ApprovalRuleError as exc:
        raise ConfirmationError(str(exc)) from None
    what = _describe(ch, db)
    pid = proposals.propose(
        db,
        actor,
        action=PRICE_ACTION,
        summary=f"Accept the supplier's price rise on {ch['po_no']}, {what} ({format_inr(rise)} more before tax)",
        payload={"tenant": tenant, "change_id": int(ch["id"]), "approver": step.approver, "delegate": step.delegate},
        required_permission="po.approve",
        value=rise,
    )
    db.execute(
        text("update po_change set status = 'waiting_approval', proposal_id = :p where id = :i"),
        {"p": pid, "i": ch["id"]},
    )
    audit.record(
        db, actor, "po.change_referred", "po", ch["po_no"],
        after={"change": ch["id"], "proposal": pid, "to": step.approver, "rise": rise}, reason=note,
    )  # fmt: skip
    who = notifications.login_of(db, tenant, step.delegate or step.approver)
    task_id = (
        _change_task(
            db, tenant, ch["po_no"], actor, kind="supplier_price_change",
            title=f"Accept or reject a price rise on {ch['po_no']}: {what}"[:200],
            assignee=who, payload={"change_id": int(ch["id"]), "proposal_id": pid},
        )
        if who else None
    )  # fmt: skip
    return {
        "status": "waiting_approval",
        "proposal_id": pid,
        "approver": name_of(db, step.approver),
        "task_id": task_id,
    }


def _named(db: Session, payload: dict[str, Any], user_id: int) -> None:
    if org_code_of(db, user_id) not in (payload.get("approver"), payload.get("delegate")):
        raise permissions.PermissionDenied(
            f"this price rise is for {name_of(db, str(payload.get('approver')))} to accept or reject"
        )


def _decide_price(
    db: Session, tenant: str, ch: dict[str, Any], user_id: int, *, accept: bool, note: str | None
) -> dict[str, Any]:
    pid = int(ch["proposal_id"])
    payload = db.execute(text("select payload from proposal where id = :i"), {"i": pid}).scalar_one()
    _named(db, dict(payload), user_id)
    try:
        if accept:
            proposals.approve(db, pid, user_id, note=note)
            outcome = str(db.execute(text("select status from po_change where id = :i"), {"i": ch["id"]}).scalar_one())
            if outcome != "accepted":
                result = db.execute(text("select result from proposal where id = :i"), {"i": pid}).scalar()
                raise ConfirmationError(f"the price could not be changed: {(result or {}).get('error', 'see the log')}")
            return {"status": "accepted"}
        why = (note or "").strip()
        if not why:
            raise ConfirmationError("a reason is needed to reject a change")
        proposals.reject(db, pid, user_id, why)
    except proposals.ProposalError as exc:
        db.rollback()
        raise ConfirmationError(str(exc)) from None
    return _reject(db, tenant, _change(db, int(ch["id"])), user_id, why)


@proposals.guard(PRICE_ACTION)
def _may_accept_price(db: Session, payload: dict[str, Any], actor: Actor) -> None:
    """Only the person the price variance rule named (or their deputy), never one of the order's makers."""
    user_id = int(actor.id)
    _named(db, payload, user_id)
    ch = _change(db, int(payload["change_id"]))
    po_workflow.refuse_maker(db, _order(db, ch["po_no"]), org_code_of(db, user_id))
    if stale_since(db, ch) is not None:
        raise proposals.StaleError("The order changed after the supplier asked for this price.")


@proposals.executor(PRICE_ACTION)
def _price_accepted(db: Session, payload: dict[str, Any], actor: Actor) -> dict[str, Any]:
    """The purchase manager accepted the price rise: the new version is made as that person."""
    user_id = int(actor.id)
    _may_accept_price(db, payload, actor)
    ch = _change(db, int(payload["change_id"]))
    if ch["status"] != "waiting_approval":
        raise ConfirmationError(f"this change is already {ch['status']}")
    return _apply(db, str(payload["tenant"]), ch, user_id, "accepted by the purchase manager")


# ---- a decline: back to the buyer to source again ------------------------------------------------------


def _accept_decline(db: Session, tenant: str, ch: dict[str, Any], user_id: int, note: str | None) -> dict[str, Any]:
    po_no = ch["po_no"]
    supplier = _supplier_name(db, _order(db, po_no)["supplier_code"])
    why = f"{supplier} cannot supply it" + (f": {ch['reason']}" if ch["reason"] else "")
    lines = db.execute(
        text("select request_no, request_line_no from po_line where po_no = :n and status <> 'cancelled'"), {"n": po_no}
    ).all()
    try:
        changes.cancel(db, tenant, po_no, user_id, why, reorder=True)
    except changes.ChangeError as exc:
        db.rollback()
        raise ConfirmationError(str(exc)) from None
    for (
        request_no,
        line_no,
    ) in lines:  # the buyer sources the line again: nothing orders it from the same supplier by itself
        db.execute(
            text(
                "update sourcing_decision set method = 'manual', route = null, rfq_no = null, needs_agreement = false, "
                "reason = :r where request_no = :n and line_no = :l"
            ),
            {"r": f"{why} ({po_no} was cancelled): a buyer sources it again", "n": request_no, "l": line_no},
        )
        db.execute(
            text("update request_line set status = 'open' where request_no = :n and line_no = :l"),
            {"n": request_no, "l": line_no},
        )
    db.execute(
        text("update po_change set status = 'withdrawn' where po_no = :p and status = 'proposed' and id <> :i"),
        {"p": po_no, "i": ch["id"]},
    )
    audit.record(
        db, user(user_id), "po.change_accepted", "po", po_no,
        after={"change": ch["id"], "kind": "decline", "lines_to_source": [f"{n}/{ln}" for n, ln in lines]}, reason=note,
    )  # fmt: skip
    _finish(db, _change(db, int(ch["id"])), "accepted", user_id, note, None)
    tasks.create_task(
        db, tenant, kind="source_again", title=f"Source again: {why} ({po_no})"[:200],
        assignee=user_id, sla_hours=24, payload={"po_no": po_no, "lines": [[n, ln] for n, ln in lines]}, actor=user(user_id),
    )  # fmt: skip
    return {"status": "accepted", "cancelled": po_no, "to_source": [f"{n} line {ln}" for n, ln in lines]}


# ---- what the order page shows -----------------------------------------------------------------------


def list_changes(db: Session, po_no: str, user_id: int) -> list[dict[str, Any]]:
    may_decide = permissions.can_anywhere(db, user_id, "po.create")
    me = org_code_of(db, user_id)
    out: list[dict[str, Any]] = []
    for r in db.execute(
        text(
            "select c.*, p.payload from po_change c left join proposal p on p.id = c.proposal_id "
            "where c.po_no = :n order by c.id desc"
        ),
        {"n": po_no},
    ).mappings():
        named = (r["payload"] or {}).get("approver"), (r["payload"] or {}).get("delegate")
        out.append(
            {
                "id": r["id"],
                "kind": r["kind"],
                "line_no": r["po_line_no"],
                "old_value": r["old_value"],
                "new_value": r["new_value"],
                "what": _describe(dict(r), db),
                "reason": r["reason"],
                "source": r["source"],
                "status": r["status"],
                "within_tolerance": r["within_tolerance"],
                "base_value": r["base_value"],
                "rise_pct": _rise(r["base_value"], r["new_value"]) if r["kind"] == "price" else None,
                "waiting_for": name_of(db, named[0]) if r["status"] == "waiting_approval" else None,
                "decision_note": r["decision_note"],
                "version_made": r["version_made"],
                "at": r["created_at"].isoformat(),
                "can_decide": (r["status"] == "proposed" and may_decide)
                or (r["status"] == "waiting_approval" and me is not None and me in named),
            }
        )
    return out


def _rise(base: str | None, new: str | None) -> str | None:
    """How far the asked price is above the first approved price, in percent, for people to read."""
    pct = po_versions.rise_pct(Decimal(base), Decimal(new)) if base and new else None
    return None if pct is None else str(pct)
