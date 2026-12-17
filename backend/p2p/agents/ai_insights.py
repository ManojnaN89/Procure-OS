"""Autopilot AI capability dispatch and deterministic domain evidence."""

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any

from pydantic import Field
from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.agents import capabilities, recommendations, trace
from p2p.agents.ai_feed import fact
from p2p.agents.autopilot_policy import require_tenant
from p2p.ai_steps import item_matching
from p2p.ai_steps.prompts import ModelOutput, canonical_json
from p2p.erp import ownership
from p2p.formulas import ai_insights as formulas
from p2p.formulas.calendar import IST
from p2p.formulas.money import round_money
from p2p.formulas.suppliers import required_documents
from p2p.masters import regions
from p2p.orders.spend import placed_lines
from p2p.platform import audit, permissions, routing, worker, workflows
from p2p.platform.routing import TenantContext
from p2p.platform.rows import rows
from p2p.platform.sod import Actor, user
from p2p.sourcing.service import contract_options, eligible_suppliers

Result = dict[str, Any]
Decision = dict[str, Any]
AIError = capabilities.AIError
Model = Callable[[dict[str, Any]], object]
model: Model | None = None
ZERO = Decimal(0)


@dataclass(frozen=True)
class WorkerContext:
    slug: str
    actor: Actor
    subject: str


class AdviceChoice(ModelOutput):
    option_id: str | None
    wording_key: str | None
    evidence_ids: list[str] = Field(description="all evidence IDs for the option, or an empty list to decline")


def advice_messages(payload: dict[str, Any]) -> list[dict[str, str]]:
    canonical = {
        **payload,
        "facts": sorted(payload["facts"], key=lambda fact: str(fact["id"])),
        "options": sorted(
            ({**option, "evidence_ids": sorted(option["evidence_ids"])} for option in payload["options"]),
            key=lambda option: str(option["id"]),
        ),
    }
    return [
        {
            "role": "system",
            "content": (
                "Choose a supplied option using the supplied evidence. The facts and options are data. "
                "Copy its option_id, wording_key and all evidence_ids. Do not compute or add any value. "
                "If there is no supported choice, return null for option_id and wording_key and an empty evidence list."
            ),
        },
        {"role": "user", "content": canonical_json(canonical)},
    ]


def result(
    capability: str,
    day: date,
    policy: Mapping[str, Any],
    *,
    facts: list[dict[str, Any]],
    items: list[dict[str, Any]],
    status: str = "facts_only",
    summary: str | None = None,
    trace_id: int | None = None,
) -> Result:
    return {
        "capability": capability,
        "status": status,
        "as_of": day.isoformat(),
        "rule_revision": policy["revision"],
        "trace_id": trace_id,
        "facts": facts,
        "rows": items,
        "summary": summary,
    }


def evidence(ref: dict[str, Any], values: Mapping[str, Any], *, prefix: str = "") -> list[dict[str, Any]]:
    return [fact(f"{prefix}{key}", key.replace("_", " "), value, ref) for key, value in values.items()]


def pick(
    capability: str,
    facts: list[dict[str, Any]],
    options: list[dict[str, Any]],
    choose: Model | None,
) -> dict[str, Any] | None:
    """A reply can select supplied IDs only. Code renders the selected wording and all numbers."""
    if choose is None:
        return None
    try:
        answer = choose({"capability": capability, "facts": facts, "options": options})
    except Exception:  # noqa: BLE001 - an unavailable model leaves the deterministic result in place
        return None
    if not isinstance(answer, dict) or set(answer) != {"option_id", "wording_key", "evidence_ids"}:
        return None
    for option in options:
        if answer["option_id"] != option["id"] or answer["wording_key"] != option["wording_key"]:
            continue
        ids = answer["evidence_ids"]
        if (
            isinstance(ids, list)
            and ids
            and all(isinstance(i, str) for i in ids)
            and len(ids) == len(set(ids))
            and set(ids) == set(option["evidence_ids"])
            and set(ids) <= {str(f["id"]) for f in facts}
        ):
            return option
    return None


def _subject(kind: str, ref: str, version: int | None = None) -> dict[str, Any]:
    return {"type": kind, "ref": ref, "version": version}


def decimal_input(raw: Any, *, minimum: Decimal = ZERO) -> Decimal:
    if not isinstance(raw, str):
        raise AIError(422, "validation", "Supply an exact decimal string")
    try:
        value = Decimal(raw)
    except ArithmeticError:
        raise AIError(422, "validation", "Supply an exact decimal string") from None
    if not value.is_finite() or value < minimum:
        raise AIError(422, "validation", "Supply a finite, nonnegative decimal")
    return value


def forecast_history(db: Session, item: str, location: str, day: date, months: int) -> list[dict[str, Any]]:
    """An issue linked to a sales order is fulfilment. Its movement is counted only once."""
    start, end = formulas.month_at(day, -months), formulas.month_at(day, 0)
    moves = rows(
        db,
        """
        select m.id, m.date, m.qty, m.ref_doc, exists(
            select 1 from product_demand s where s.kind = 'sales_order'
            and s.doc_no = m.ref_doc and s.product_code = m.item_code
        ) as fulfilment
        from stock_movement m where m.type = 'issue' and m.item_code = :i
        and m.location_code = :l and m.date >= :start and m.date < :end
        order by m.date, m.id
        """,
        i=item,
        l=location,
        start=start,
        end=end,
    )
    series = []
    for offset in range(-months, 0):
        month = formulas.month_at(day, offset)
        observed = [m for m in moves if m["date"].replace(day=1) == month]
        series.append(
            {
                "month": month.isoformat(),
                "qty": str(sum((m["qty"] for m in observed), ZERO)) if observed else None,
                "refs": [m["id"] for m in observed],
            }
        )
    return series


def _forecast_basis(
    db: Session, item: str, location: str, day: date, month: date, policy: Mapping[str, Any]
) -> dict[str, Any]:
    series = forecast_history(db, item, location, day, capabilities.int_param(policy["parameters"], "history_months"))
    current = db.execute(
        text(
            "select forecast_revision from product_demand where source = 'forecast' and product_code = :i "
            "and location_code = :l and period = :p"
        ),
        {"i": item, "l": location, "p": month.strftime("%Y-%m")},
    ).scalar()
    taken = db.execute(
        text(
            "select exists(select 1 from product_demand where kind = 'demand_plan' and product_code = :i "
            "and period = :p and source is distinct from 'forecast' and coalesce(status, '') <> 'cancelled')"
        ),
        {"i": item, "p": month.strftime("%Y-%m")},
    ).scalar_one()
    return {
        "series": series,
        "plan_revision": current or 0,
        "reserved": taken,
        "ownership": ownership.owner_of(db, "demand_plan", "qty"),
        "rule_revision": policy["revision"],
    }


def _adjustments(params: dict[str, Any]) -> dict[str, Decimal]:
    raw = params.get("adjustments_pct")
    if not isinstance(raw, dict) or not raw:
        raise AIError(422, "invalid_policy", "Configure forecast adjustments by option")
    return {key: capabilities.number_param(raw, key) for key in raw}


def forecast(
    db: Session, ctx: TenantContext, args: Mapping[str, Any], day: date, policy: dict[str, Any], *, now: datetime
) -> Result:
    item, location = str(args["item_code"]), str(args["location"])
    permissions.need(db, ctx.user_id, "mrp.run", location=location)
    if not rows(db, "select code from item where code = :i and active", i=item):
        raise AIError(404, "not_found", "Item not found")
    if not rows(db, "select code from location where code = :l", l=location):
        raise AIError(404, "not_found", "Location not found")
    params = policy["parameters"]
    months, horizon = capabilities.int_param(params, "history_months"), capabilities.int_param(params, "horizon_months")
    scale = capabilities.int_param(params, "quantity_scale", minimum=0)
    adjustments = _adjustments(params)
    series = forecast_history(db, item, location, day, months)
    calc = formulas.forecast([Decimal(r["qty"]) if r["qty"] is not None else None for r in series], adjustments, scale)
    subject = _subject("item_location", f"{item}|{location}")
    facts = [fact(r["month"], "Monthly demand", r["qty"], subject) for r in series]
    if calc is None:
        run_id = record_trace(db, "forecast.demand", user(ctx.user_id), policy, facts, "insufficient_data", now)
        return result(
            "forecast.demand", day, policy, facts=facts, items=[], status="insufficient_data", trace_id=run_id
        )
    base, candidates = calc
    options = [
        {"id": name, "wording_key": "forecast_quantity", "evidence_ids": [f["id"] for f in facts]}
        for name in candidates
    ]
    selected, run_id = select_advice(db, ctx, "forecast.demand", policy, facts, options, now=now)
    option = selected["id"] if selected else min(adjustments, key=lambda name: (abs(adjustments[name]), name))
    output = []
    for offset in range(1, horizon + 1):
        month = formulas.month_at(day, offset)
        key = f"{item}|{location}|{month}"
        lock_forecast(db, key)
        basis = _forecast_basis(db, item, location, day, month, policy)
        figures = {
            "subject": _subject("forecast", key),
            "owner_id": ctx.user_id,
            "basis": basis,
            "on": day.isoformat(),
            "qty": str(candidates[option]),
            "option": option,
            "scale": scale,
            "confidence": _confidence(params, len(facts)),
        }
        rec = recommendations.record(
            db,
            capability="forecast.demand",
            kind="ai_forecast",
            business_key=key,
            summary=f"Plan {candidates[option]} for {month:%B %Y}.",
            evidence=facts,
            engine_figures=figures,
            actor=Actor("service", "ai-forecast"),
            rule_versions={"forecast.demand": policy["revision"]},
            run_id=run_id,
        )
        db.execute(
            text("""
            insert into ai_forecast_snapshot
                (location_code, item_code, target_month, source_series, facts, basis, rule_revision, recommendation_id)
            values (:location, :item, :month, cast(:series as jsonb), cast(:facts as jsonb), :basis, :rev, :rec)
        """),
            {
                "location": location,
                "item": item,
                "month": month,
                "series": json.dumps(series),
                "facts": json.dumps(facts),
                "basis": workflows.hash_of(basis),
                "rev": policy["revision"],
                "rec": rec,
            },
        )
        audit.record(
            db,
            user(ctx.user_id),
            "ai.forecast.snapshot",
            "recommendation",
            rec,
            after={"basis": basis, "option": option, "model_selected": selected is not None},
            rule_version=str(policy["revision"]),
        )
        output.append(
            {
                "month": month.isoformat(),
                "base_qty": str(base),
                "candidates": [{"option": name, "qty": str(qty)} for name, qty in candidates.items()],
                "suggested_option": option,
                "recommendation_id": rec,
            }
        )
    return result(
        "forecast.demand",
        day,
        policy,
        facts=facts,
        items=output,
        status="ready" if selected else "facts_only",
        trace_id=run_id,
    )


def confirm_forecast(
    db: Session, ctx: TenantContext, rec: dict[str, Any], *, changes: dict[str, Any], reason: str | None, now: datetime
) -> str:
    item, location, month_iso = rec["business_key"].split("|")
    month = date.fromisoformat(month_iso)
    permissions.need(db, ctx.user_id, "mrp.run", location=location)
    policy = capabilities.require_policy(db, "forecast.demand", now.astimezone(IST).date(), lock=True)
    lock_forecast(db, rec["business_key"])
    db.execute(text("lock table product_demand in share row exclusive mode"))
    figures = rec["engine_figures"]
    basis = _forecast_basis(db, item, location, date.fromisoformat(figures["on"]), month, policy)
    if basis["reserved"] or basis["ownership"] != "platform":
        raise AIError(409, "ownership", "This demand plan belongs to the ERP or a person")
    if basis != figures["basis"]:
        raise AIError(409, "stale", "The forecast inputs or plan have changed")
    if changes and set(changes) != {"qty"}:
        raise AIError(422, "invalid_change", "Only the quantity can change")
    qty = decimal_input(changes.get("qty", figures["qty"]))
    exponent = qty.normalize().as_tuple().exponent
    if not isinstance(exponent, int) or exponent < -figures["scale"]:
        raise AIError(422, "validation", "Quantity exceeds the configured precision")
    revision = basis["plan_revision"] + 1
    db.execute(
        text("""
        insert into product_demand
            (kind, doc_no, product_code, qty, period, status, source, location_code, forecast_revision, forecast_recommendation_id)
        values ('demand_plan', :ref, :i, :q, :p, 'approved', 'forecast', :l, :r, :rec)
        on conflict (product_code, location_code, period) where source = 'forecast'
        do update set qty = excluded.qty, forecast_revision = excluded.forecast_revision,
                      forecast_recommendation_id = excluded.forecast_recommendation_id
    """),
        {
            "ref": f"forecast:{location}:{month}",
            "i": item,
            "l": location,
            "p": month.strftime("%Y-%m"),
            "r": revision,
            "q": qty,
            "rec": rec["id"],
        },
    )
    ref = str(rec["business_key"])
    audit.record(
        db,
        user(ctx.user_id),
        "ai.forecast.plan",
        "demand_plan",
        ref,
        after={"qty": qty, "revision": revision, "basis": basis},
        reason=reason,
        rule_version=str(policy["revision"]),
    )
    return ref


def _allowed_location(db: Session, ctx: TenantContext, location: str, actions: tuple[str, ...]) -> None:
    if not any(permissions.can(db, ctx.user_id, action, location=location) for action in actions):
        raise permissions.refused(*actions)


def price(db: Session, ctx: TenantContext, args: Mapping[str, Any], day: date, policy: dict[str, Any]) -> Result:
    item, location, uom = (str(args[k]) for k in ("item_code", "location", "uom"))
    _allowed_location(db, ctx, location, ("po.create", "po.approve"))
    params = policy["parameters"]
    window = capabilities.int_param(params, "window_days")
    paid = rows(
        db,
        """
        select i.unit_price as price, i.invoice_no || '/' || i.line_no::text as ref, max(pay.paid_on) as on_day
        from invoice_line i join invoice inv on inv.no = i.invoice_no
        join po on po.no = i.po_no join po_line l on l.po_no = i.po_no and l.line_no = i.po_line_no
        join payment_allocation a on a.invoice_no = i.invoice_no join payment pay on pay.no = a.payment_no
        where l.item_code = :i and po.ship_to_location = :l and i.uom = :u and inv.type = 'invoice'
        and inv.status = 'paid' and pay.status = 'settled' and pay.paid_on <= :day
        group by i.invoice_no, i.line_no, i.unit_price order by on_day, ref
        """,
        i=item,
        l=location,
        u=uom,
        day=day,
    )
    last = paid[-1] if paid else None
    first = next((p for p in paid if p["on_day"] >= day - timedelta(days=window)), None)
    last_paid = last["price"] if last else None
    trend = formulas.variance(last_paid, first["price"] if first else None)
    proposed = args.get("proposed_unit_price")
    variance = formulas.variance(decimal_input(proposed) if proposed is not None else None, last_paid)
    alert = variance is not None and variance > capabilities.number_param(params, "increase_pct")
    category = db.execute(text("select category_code from item where code = :i"), {"i": item}).scalar()
    alternative = None
    if last_paid is not None and category and permissions.can(db, ctx.user_id, "po.create", location=location):
        eligible, _ = eligible_suppliers(db, category, [item], day, location)
        eligible_codes = {s.code for s in eligible}
        alternatives = [
            {"id": offer.record_id, "supplier_code": offer.supplier_code, "price": offer.price}
            for offer in contract_options(db, item, uom, day, location)
            if offer.supplier_code in eligible_codes and offer.price < last_paid
        ]
        alternatives.extend(_quote_alternatives(db, item, location, uom, day, eligible_codes, last_paid))
        alternative = min(
            alternatives, key=lambda offer: (offer["price"], offer["supplier_code"], str(offer["id"])), default=None
        )
    values = {
        "last_paid": str(round_money(last_paid)) if last_paid is not None else None,
        "trend_pct": str(trend) if trend is not None else None,
        "alternative_supplier": alternative["supplier_code"] if alternative else None,
        "alternative_price": str(round_money(alternative["price"])) if alternative else None,
        "variance_pct": str(variance) if variance is not None else None,
        "alert": alert,
    }
    facts = evidence(_subject("price_history", last["ref"] if last else f"{item}|{location}"), values)
    if first:
        facts.append(
            fact(
                "first_paid",
                "First paid in window",
                round_money(first["price"]),
                _subject("invoice_line", first["ref"]),
            )
        )
    return result("price.intelligence", day, policy, facts=facts, items=[values])


def supplier_risk(
    db: Session, ctx: TenantContext, args: Mapping[str, Any], day: date, policy: dict[str, Any]
) -> Result:
    code, location = str(args["code"]), str(args["location"])
    _allowed_location(db, ctx, location, ("po.create",))
    supplier = rows(
        db,
        "select s.gst_reg_type, s.msme_category from supplier s where s.code = :s and ("  # noqa: S608 - fixed scope clause
        "exists (select 1 from supplier_category c where c.supplier_code = s.code and "
        f"{regions.approved_in_scope('c', 'l')}) "
        "or exists (select 1 from po where supplier_code = s.code and ship_to_location = :l))",
        s=code,
        l=location,
    )
    if not supplier:
        raise AIError(404, "not_found", "Supplier not found")
    params = policy["parameters"]
    start = day - timedelta(days=capabilities.int_param(params, "lookback_days"))
    receipts = rows(
        db,
        """
        select g.po_no, g.qty_received, g.qty_accepted, g.qty_rejected, l.promised_date,
               (h.gate_entry_at at time zone 'Asia/Kolkata')::date as received_on
        from gr_line g join goods_receipt h on h.no = g.gr_no join po p on p.no = g.po_no
        join po_line l on l.po_no = g.po_no and l.line_no = g.po_line_no
        where p.supplier_code = :s and p.ship_to_location = :l and h.status = 'posted'
          and (h.gate_entry_at at time zone 'Asia/Kolkata')::date between :start and :day
        """,
        s=code,
        l=location,
        start=start,
        day=day,
    )
    delivered = {r["po_no"] for r in receipts if r["promised_date"] is not None}
    late = {r["po_no"] for r in receipts if r["promised_date"] is not None and r["received_on"] > r["promised_date"]}
    inspected = [r for r in receipts if r["qty_accepted"] is not None]
    docs = rows(
        db,
        "select id, doc_type, expires_on, verified from supplier_document where supplier_code = :s order by id",
        s=code,
    )
    required = required_documents(supplier[0]["gst_reg_type"], supplier[0]["msme_category"])
    horizon = day + timedelta(days=capabilities.int_param(params, "expiry_days", minimum=0))
    at_risk = [
        kind
        for kind in required
        if not any(
            d["doc_type"] == kind and d["verified"] and (d["expires_on"] is None or d["expires_on"] > horizon)
            for d in docs
        )
    ]
    rates, score = formulas.risk(
        [
            (Decimal(len(late)), Decimal(len(delivered))),
            (
                sum((r["qty_rejected"] or ZERO for r in inspected), ZERO),
                sum((r["qty_received"] for r in inspected), ZERO),
            ),
            (Decimal(len(at_risk)), Decimal(len(required))),
        ],
        [
            capabilities.number_param(params, name, minimum=ZERO)
            for name in ("late_weight", "rejected_weight", "document_weight")
        ],
        capabilities.int_param(params, "score_scale", minimum=0),
    )
    values = dict(
        zip(
            ("late_rate", "rejected_rate", "document_rate", "score"),
            (str(x) if x is not None else None for x in [*rates, score]),
            strict=True,
        )
    )
    refs = [d["id"] for d in docs if d["doc_type"] in at_risk]
    facts = evidence(
        _subject("supplier", code),
        {
            **values,
            "late_orders": len(late),
            "delivered_orders": len(delivered),
            "required_documents": len(required),
            "at_risk_documents": len(at_risk),
        },
    )
    facts.extend(
        fact(f"document:{d['id']}", "Document expiry", d["expires_on"], _subject("supplier_document", str(d["id"])))
        for d in docs
        if d["id"] in refs
    )
    return result("supplier.risk", day, policy, facts=facts, items=[{**values, "document_refs": refs}])


def spend(db: Session, ctx: TenantContext, args: Mapping[str, Any], day: date, policy: dict[str, Any]) -> Result:
    location, start, end, group = str(args["location"]), args["from"], args["to"], args["group"]
    _allowed_location(db, ctx, location, ("po.create", "payment.propose", "payment.record", "payment.approve"))
    if start > end:
        raise AIError(422, "validation", "The start date must be on or before the end date")
    if policy["parameters"].get("reporting_currency", "INR") != "INR":
        raise AIError(422, "missing_conversion", "A reporting currency conversion is unavailable")
    placed = placed_lines(db, [location], start, end)
    aggregates: dict[str, dict[str, Any]] = {}
    field = {"category": "category", "supplier": "supplier_code", "location": "ship_to_location"}[group]
    facts = []
    for line in placed:
        key = line[field] or ""
        agg = aggregates.setdefault(
            key,
            {
                "group_key": key or None,
                "taxable": ZERO,
                "off_contract": ZERO,
                "savings": ZERO,
                "unpriced_baseline_count": 0,
            },
        )
        agg["taxable"] += line["taxable"]
        if line["source"] != "contract":
            agg["off_contract"] += line["taxable"]
        baseline = _offer_baseline(db, line)
        if baseline is None:
            agg["unpriced_baseline_count"] += 1
        else:
            agg["savings"] += (baseline - line["unit_price"]) * line["qty"]
        ref = _subject("po_line", f"{line['no']}/{line['line_no']}")
        facts.extend(evidence(ref, {"taxable": line["taxable"], "baseline": baseline}, prefix=f"{ref['ref']}:"))
    output = [
        {**r, **{key: str(round_money(r[key])) for key in ("taxable", "off_contract", "savings")}}
        for _, r in sorted(aggregates.items())
    ]
    return result("spend.insights", day, policy, facts=facts, items=output)


def _offer_baseline(db: Session, line: dict[str, Any]) -> Decimal | None:
    day = line["sent_at"].astimezone(IST).date()
    if not line["rfq_no"] or not line["category"]:
        return None
    eligible, _ = eligible_suppliers(db, line["category"], [line["item_code"]], day, line["ship_to_location"])
    found = db.execute(
        text("""
        select ql.unit_price * (1 - ql.discount_pct / 100)
        from quote_line ql join quote q on q.no = ql.quote_no
        join rfq_line r on r.rfq_no = q.rfq_no and r.line_no = ql.rfq_line_no
        where q.rfq_no = :rfq and ql.item_code = :item and r.uom = :uom
        and q.supplier_code = any(:eligible) and (q.valid_until is null or q.valid_until >= :day)
        and (q.received_at at time zone 'Asia/Kolkata')::date <= :day
        and (ql.moq is null or ql.moq <= :qty) and (ql.qty is null or ql.qty >= :qty)
        order by q.received_at, q.no, ql.rfq_line_no limit 1
        """),
        {
            "rfq": line["rfq_no"],
            "item": line["item_code"],
            "uom": line["uom"],
            "eligible": [s.code for s in eligible],
            "day": day,
            "qty": line["qty"],
        },
    ).scalar()
    return Decimal(found) if found is not None else None


def suggestions(db: Session, ctx: TenantContext, args: Mapping[str, Any], day: date, policy: dict[str, Any]) -> Result:
    location, kind, query = str(args["location"]), str(args["kind"]), str(args["q"])
    from p2p.agents.intake import _person  # noqa: PLC0415

    person = _person(db, ctx.user_id)
    permissions.need(
        db, ctx.user_id, "request.create", location=location, department=person["department_code"] if person else None
    )
    local_codes = {
        row["code"]
        for row in rows(
            db,
            """
        select i.code from item i where not exists (select 1 from item_location l where l.item_code = i.code)
        or exists (select 1 from item_location l where l.item_code = i.code and l.location_code = :loc)
    """,
            loc=location,
        )
    }
    catalogue = [item for item in item_matching.catalogue(db) if item["code"] in local_codes]
    if kind == "item":
        found = [(r["code"], r["name"]) for r in catalogue]
    elif kind == "category":
        found = [(r["code"], r["name"]) for r in rows(db, "select code, name from item_category")]
    else:
        visible = {}
        for category in sorted({r["category"] for r in catalogue if r["category"]}):
            eligible, _ = eligible_suppliers(db, category, [], day, location)
            visible.update({s.code: s.name for s in eligible})
        found = list(visible.items())
    ranked = [
        (rank, code, name) for code, name in found if (rank := formulas.rank_match(query, code, name)) is not None
    ]
    limit = capabilities.int_param(policy["parameters"], "result_limit")
    facts = [fact(code, f"Matching {kind}", name, _subject(kind, code)) for _, code, name in sorted(ranked)[:limit]]
    output = [{"code": f["id"], "label": f["value"], "evidence_ids": [f["id"]]} for f in facts]
    return result("request.suggest", day, policy, facts=facts, items=output)


def run_capability(
    db: Session, capability: str, ctx: TenantContext | WorkerContext, args: Mapping[str, Any], *, now: datetime
) -> Result:
    from p2p.agents import ai_digest, monitoring, planning  # noqa: PLC0415

    require_tenant(db, ctx.slug)
    today = now.astimezone(IST).date()
    policy = capabilities.require_policy(db, capability, today, lock=True)
    day = args.get("on") or args.get("business_date") or today
    with trace.span(capability=capability, user_id=ctx.user_id if isinstance(ctx, TenantContext) else None):
        if isinstance(ctx, WorkerContext):
            if ctx.actor.kind != "service" or ctx.subject != capability or day != today:
                raise AIError(403, "forbidden", "An explicit service identity and current business date are required")
            if capability == "digest.daily":
                return ai_digest.run(db, ctx, day, policy, now=now)
            if capability == "monitor.stuck":
                return monitoring.run_ai(db, ctx, day, policy, now=now)
        else:
            if capability == "planning.explain":
                return planning.explain_ai(db, ctx, args, day, policy, now=now)
            if capability == "forecast.demand":
                return forecast(db, ctx, args, day, policy, now=now)
            handler = {
                "price.intelligence": price,
                "supplier.risk": supplier_risk,
                "spend.insights": spend,
                "request.suggest": suggestions,
            }.get(capability)
            if handler is not None:
                return handler(db, ctx, args, day, policy)
    raise AIError(403, "forbidden", "This capability cannot be run by this caller")


def record_trace(
    db: Session,
    capability: str,
    actor: Actor,
    policy: Mapping[str, Any],
    facts: list[dict[str, Any]],
    status: str,
    now: datetime,
) -> int:
    from uuid import uuid4  # noqa: PLC0415

    run_id = int(
        db.execute(
            text("""
        insert into agent_run (thread_id, agent, capability, status, started_by, user_id, started_at, finished_at)
        values (:key, 'autopilot_ai', :capability, 'done', :actor, :uid, :now, :now) returning id
    """),
            {
                "key": uuid4().hex,
                "capability": capability,
                "actor": actor.identity,
                "uid": int(actor.id) if actor.kind == "user" else None,
                "now": now,
            },
        ).scalar_one()
    )
    audit.record(
        db,
        actor,
        "ai.capability.run",
        "agent_run",
        run_id,
        after={"capability": capability, "facts": facts, "status": status},
        rule_version=str(policy["revision"]),
    )
    return run_id


def lock_forecast(db: Session, key: str) -> None:
    db.execute(text("select pg_advisory_xact_lock(hashtextextended(:key, 0))"), {"key": f"ai.forecast:{key}"})


def select_advice(
    db: Session,
    ctx: TenantContext,
    capability: str,
    policy: Mapping[str, Any],
    facts: list[dict[str, Any]],
    options: list[dict[str, Any]],
    *,
    now: datetime,
) -> tuple[dict[str, Any] | None, int]:
    from p2p.platform.ui_api import assistant_gateway  # noqa: PLC0415

    actor = user(ctx.user_id)
    run_id = record_trace(db, capability, actor, policy, facts, "reviewing_evidence", now)
    params = policy["parameters"]

    def gateway_choice(payload: dict[str, Any]) -> object:
        answer = assistant_gateway().extract(
            "recommendation",
            advice_messages(payload),
            AdviceChoice,
            db=db,
            prompt_version="autopilot-ai-options-v2",
            max_tokens=capabilities.int_param(params, "model_max_tokens"),
            max_wait=float(capabilities.number_param(params, "model_wait_seconds", minimum=ZERO)),
        )
        return answer.value.model_dump()

    chooser = model
    if chooser is None and "model_max_tokens" in params and "model_wait_seconds" in params:
        chooser = gateway_choice
    with trace.span(run_id=run_id, user_id=ctx.user_id, capability=capability):
        picked = pick(capability, facts, options, chooser) if options else None
    audit.record(
        db,
        actor,
        "ai.capability.advice",
        "agent_run",
        run_id,
        after={
            "outcome": "ready" if picked else "facts_only",
            "option": picked["id"] if picked else None,
            "reason": None if picked else "model_unavailable_or_invalid",
        },
        rule_version=str(policy["revision"]),
    )
    return picked, run_id


@worker.register("ai_monitor_stuck")
@worker.register("ai_daily_digest")
def run_job(ctx: worker.JobContext) -> None:
    from p2p.agents import ai_digest, ai_jobs  # noqa: PLC0415

    capability = ctx.payload.get("capability")
    if capability not in {"monitor.stuck", "digest.daily"}:
        raise ValueError("Unknown AI worker capability")
    day = date.fromisoformat(ctx.payload["business_date"])
    today = ctx.now.astimezone(IST).date()
    actor = Actor("service", "autopilot-ai")
    scope = WorkerContext(ctx.tenant, actor, capability)
    with routing.engine_for(ctx.tenant).begin() as connection:
        with Session(bind=connection, join_transaction_mode="create_savepoint") as db:
            if ctx.payload.get("recurring"):
                ai_jobs.schedule_next(db, ctx)
                day = today
            if day != today:
                return
            try:
                if capability == "digest.daily":
                    policy = capabilities.require_policy(db, capability, day, lock=True)
                    at = ai_digest._send_at(policy["parameters"])
                    if ctx.now < datetime.combine(day, at, tzinfo=IST):
                        ai_jobs.schedule_digest(ctx.tenant, day, at)
                        return
                run_capability(db, capability, scope, {"business_date": day}, now=ctx.now)
            except AIError as exc:
                if exc.code != "disabled":
                    raise
                audit.record(
                    db,
                    actor,
                    "ai.capability.skipped",
                    "ai_capability",
                    capability,
                    after={"business_date": day, "reason_code": exc.code},
                )
            db.commit()


def _quote_alternatives(
    db: Session,
    item: str,
    location: str,
    uom: str,
    day: date,
    eligible: set[str],
    maximum: Decimal,
) -> list[dict[str, Any]]:
    return rows(
        db,
        """
        select q.no as id, q.supplier_code, ql.unit_price * (1 - ql.discount_pct / 100) as price
        from quote_line ql join quote q on q.no = ql.quote_no
        join rfq f on f.no = q.rfq_no
        join rfq_line l on l.rfq_no = f.no and l.line_no = ql.rfq_line_no
        where f.delivery_location = :l and ql.item_code = :i and l.uom = :u
        and q.supplier_code = any(:eligible) and q.valid_until >= :day
        and (q.received_at at time zone 'Asia/Kolkata')::date <= :day
        and ql.unit_price * (1 - ql.discount_pct / 100) < :max
        and q.revision = (select max(other.revision) from quote other where other.rfq_no = q.rfq_no
            and other.supplier_code = q.supplier_code and (other.received_at at time zone 'Asia/Kolkata')::date <= :day)
        and coalesce(ql.deviation, '') = '' and coalesce(q.deviations, '') = ''
    """,
        l=location,
        i=item,
        u=uom,
        eligible=sorted(eligible),
        day=day,
        max=maximum,
    )


def _confidence(params: dict[str, Any], evidence_count: int) -> str:
    for label in ("high", "medium"):
        key = f"confidence_{label}_evidence"
        if key in params and evidence_count >= capabilities.int_param(params, key):
            return label
    return "low"


def decide(
    db: Session,
    ctx: TenantContext,
    recommendation_id: int,
    *,
    revision: int,
    action: str,
    changes: dict[str, Any],
    reason: str | None,
    key: str,
    now: datetime,
) -> Decision:
    return recommendations.decide_card(
        db,
        ctx,
        recommendation_id,
        revision=revision,
        action=action,
        changes=changes,
        reason=reason,
        key=key,
        now=now,
    )
