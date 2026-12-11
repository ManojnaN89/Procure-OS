"""The header of one decision page: what it is, why it is with this person, up to four facts, the flags that say something
is wrong, and who may do what. Read only; nothing is decided here (the page posts to the document's own approve, reject and
return routes, or to the proposal's).

A decision is shown only while it waits for this person: it must be in their inbox (`approval_inbox.entries`), and what
they may do comes from what the document already says (`approval.can_act`, `award_decision.can_decide`, the proposal's
permission), never worked out again here. Facts are chosen per type, never more than four; a flag exists only when a number
or a rule says so, and states the number.
"""

from datetime import date, datetime
from decimal import Decimal
from typing import Any

from fastapi import HTTPException
from sqlalchemy.orm import Session

from p2p.approvals import budget as budgets
from p2p.approvals import rules as approval_rules
from p2p.formulas import approvals as rules
from p2p.formulas.boards import PRODUCTION_SOON_DAYS
from p2p.formulas.calendar import business_today
from p2p.formulas.money import format_inr, format_qty
from p2p.formulas.words import count, unit_words
from p2p.platform import approval_inbox as inbox
from p2p.platform import routing
from p2p.platform.rows import rows as _rows

Fact = dict[str, Any]
Flag = dict[str, str]


def _d(value: Any) -> Decimal:
    return Decimal(str(value))


def day(value: Any) -> str:
    """'30 Nov' for a date or a timestamp."""
    if not value:
        return ""
    d = (
        value.date()
        if isinstance(value, datetime)
        else value
        if isinstance(value, date)
        else date.fromisoformat(str(value)[:10])
    )
    return f"{d.day} {d:%b}"


def person(label: Any) -> str:
    """A requester's name from a label that may carry where the request came from ('Stock check SC-000006 · Rahul')."""
    return str(label or "").split(" · ")[-1]


def fact(label: str, *, money: Any = None, text: str = "", when: Any = None, sub: str = "", tone: str = "") -> Fact:
    """One of the four facts: a label, then an amount, a date or words, and a small line under it."""
    out: Fact = {"label": label, "sub": sub, "tone": tone}
    if money is not None:
        out["money"] = str(_d(money))
    elif when:
        out["date"] = str(when)[:10]
    else:
        out["text"] = text
    return out


def flag(tone: str, text: str) -> Flag:
    return {"tone": tone, "text": text}


def header(kind: str, ref: str, doc_no: str, title: str, who: str, why: str, facts: list[Fact], flags: list[Flag],
           can: dict[str, bool], **more: Any) -> dict[str, Any]:  # fmt: skip
    assert len(facts) <= 4, "a decision page shows at most four facts"
    return {"type": kind, "ref": ref, "doc_no": doc_no, "title": title, "who": who, "why": why, "facts": facts,
            "flags": flags, "can": can, **more}  # fmt: skip


# ---- requisition ------------------------------------------------------------------------------------------------------


def requisition(db: Session, ctx: routing.TenantContext, ref: str) -> dict[str, Any]:
    from p2p.platform import ui_api  # noqa: PLC0415 - the page assembles what the API already says

    r = ui_api.get_requisition(ref, db, ctx)
    approval = r["approval"]
    amount = _d(r["amount"])
    lines = [ln for ln in r["lines"] if ln["status"] != "cancelled"]
    levels = [
        {k: _d(b[k]) for k in ("budget", "committed", "requested")} | {"b": b} for b in approval.get("budget") or []
    ]
    tight = rules.tightest(levels)
    department = (_rows(db, "select d.name from request q join department d on d.code = q.department_code where q.no = :n", n=ref)
                  or [{"name": ""}])[0]["name"]  # fmt: skip
    one = lines[0] if len(lines) == 1 else None
    sub = (
        f"{format_qty(one['qty'])} {unit_words(one['uom'])} × {format_inr(one['est_price'])}, before GST"
        if one and one.get("est_price") is not None
        else f"{count(len(lines), 'line')}, before GST"
    )
    facts = [
        fact("Value", money=amount, sub=sub),
        fact("Due date", when=r["need_by"], sub=r.get("ship_to_name") or ""),
        fact("Requested by", text=person(r["requested_by"]), sub=department),
    ]
    flags: list[Flag] = []
    if tight:
        b = tight["b"]
        left = rules.budget_left_after(tight["budget"], tight["committed"], tight["requested"])
        facts.append(
            fact("Budget left after", money=left, sub=f"{b['used_pct']}% used", tone="bad" if left < 0 else "")
        )
        if left < 0:
            flags.append(flag("red", f"Over budget by {format_inr(-left)}"))
        elif _d(b["used_pct"]) >= _d(b.get("warn_pct") or 90):
            flags.append(flag("amber", f"Budget {b['used_pct']}% used once this request is counted"))
    standard = [ln for ln in lines if not _is_reference(ln.get("est_source"))]
    if standard:
        flags.append(
            flag(
                "amber",
                f"{count(len(standard), 'line')} priced at the standard price only, no contract or last price paid",
            )
        )
    # the rule of the step waiting now (a '+' row adds a step of its own), in plain words; its code is on hover
    step = next((s for s in approval.get("steps") or [] if s["status"] == "pending" and s.get("rule_words")), approval)
    why = step.get("rule_words") or "Your approval is the next step in the rule chain"
    who = f"Raised by {person(r['requested_by'])} · {day(r.get('submitted_at') or r.get('created_at'))}"
    return header("requisition", ref, ref, f"{ref} · {inbox_what(lines)} · {format_inr(amount)}", who, why, facts, flags,
                  {"approve": bool(approval["can_act"]), "return": bool(approval["can_act"]), "reject": bool(approval["can_act"])},
                  name=inbox_what(lines), value=str(amount), rule=step.get("rule_label"))  # fmt: skip


def _is_reference(source: str | None) -> bool:
    from p2p.formulas.savings import is_reference  # noqa: PLC0415

    return is_reference(source)


def inbox_what(lines: list[dict[str, Any]]) -> str:
    names = [str(ln["name"]) for ln in lines]
    return (
        names[0] + (f" and {count(len(names) - 1, 'more line')}" if len(names) > 1 else "") if names else "Requisition"
    )


# ---- purchase order ---------------------------------------------------------------------------------------------------

REFERENCE_WORDS = {"last_paid": "last paid", "contract": "the contract rate", "estimate": "the estimate"}


def purchase_order(db: Session, ctx: routing.TenantContext, ref: str) -> dict[str, Any]:
    from p2p.orders import touchless  # noqa: PLC0415
    from p2p.platform import ui_api  # noqa: PLC0415
    from p2p.suppliers import scoring  # noqa: PLC0415

    po = ui_api.get_purchase_order(ref, db, ctx)
    approval = po["approval"]
    total, taxable = _d(po["total"]), _d(po["taxable"])
    tax = total - taxable
    lines = [ln for ln in po["lines"] if ln.get("status") != "cancelled"]
    due = min((ln["due"] for ln in lines if ln.get("due")), default=None)
    need = min((ln["need_by"] for ln in lines if ln.get("need_by")), default=None)
    score = scoring.score_supplier(db, po["supplier_code"], business_today()).total
    contract = any(ln.get("source") == "contract" for ln in lines)
    facts = [
        fact("Supplier", text=po["supplier"], sub=f"Score {int(_d(score))} / 100"),
        fact("Value", money=taxable, sub=f"before GST · GST {format_inr(tax)}"),
        fact("Delivery date", when=due, sub=f"Needed by {day(need)}" if need and need != due else ""),
        fact("Priced from", text="Contract rate" if contract else "Winning quote",
             sub=str(po.get("contract_code") or "") or f"Quote {format_inr(taxable)} before GST"),
    ]  # fmt: skip
    flags: list[Flag] = []
    for ln in lines:
        v = ln.get("variance")
        if v and _d(v["pct"]) > 0:
            words = REFERENCE_WORDS.get(v["kind"], "the reference price")
            flags.append(flag(
                "amber",
                f"Price {v['pct']}% above {words}: {format_inr(v['po_price'])} against {format_inr(v['reference_price'])} "
                f"(+{format_inr(_d(v['per_unit']) * _d(v['qty']))} on {format_qty(v['qty'])} {unit_words(ln['uom'])})",
            ))  # fmt: skip
    offers = [
        o
        for rec in po.get("supplier_recommendations") or []
        for o in (rec.get("explanation") or {}).get("offers") or []
    ]
    if offers and len({o["supplier_code"] for o in offers}) == 1 and not contract:
        flags.append(flag("amber", "Only one quote was received"))
    status = _rows(db, "select status from supplier where code = :c", c=po["supplier_code"])
    if status and status[0]["status"] not in ("active", "approved"):
        flags.append(flag("red", f"Supplier is {status[0]['status']}"))
    for b in approval.get("budget") or []:
        if b.get("status") == "over":
            flags.append(flag("red", f"Over budget by {format_inr(b['over_by'])}"))
            break
    code, version = approval.get("rule_code"), approval.get("rule_version")
    if not code or approval_rules.band_covers(db, "po", code, version, taxable):
        why = approval.get("rule_words") or "Your approval is the next step in the rule chain"
    else:  # the order went up to this band because nobody in its own band may approve it
        why = rules.moved_up_sentence(touchless.buyer_tier_top(db, business_today()), taxable)
    who = f"Raised by {po.get('buyer_name') or ''} · {day(po.get('created_at'))}"
    return header("purchase_order", ref, ref, f"{ref} · {po['supplier']} · {format_inr(taxable)}", who, why, facts, flags,
                  {"approve": bool(approval["can_act"]), "return": bool(approval["can_act"]), "reject": bool(approval["can_act"])},
                  needs_code=bool(approval.get("needs_code")), version=approval.get("version") or po.get("version"),
                  name=str(po["supplier"]), value=str(taxable), rule=approval.get("rule_label"))  # fmt: skip


# ---- award ------------------------------------------------------------------------------------------------------------


def _offer(rfq: dict[str, Any], line_no: int, code: str) -> dict[str, Any] | None:
    for line in rfq["comparison"]["lines"]:
        if line["rfq_line_no"] == line_no:
            return next((o for o in line["offers"] if o["supplier_code"] == code), None)
    return None


def _failed_must_haves(offers: list[dict[str, Any]]) -> list[str]:
    return [str(c.get("detail") or c["name"]) for o in offers for c in o.get("checks") or [] if not c.get("pass", True)]


def award(db: Session, ctx: routing.TenantContext, ref: str) -> dict[str, Any]:
    from p2p.platform import ui_api  # noqa: PLC0415

    rfq = ui_api.get_rfq(ref, db, ctx)
    waiting, decision = rfq.get("award_waiting"), rfq.get("award_decision")
    if waiting:  # an award with too few quotes, or to a supplier that fails a must-have: a proposal
        picks = {int(ln["line_no"]): [p["supplier_code"] for p in ln["picked"]] for ln in waiting["lines"]}
        value, reason, by, since = (
            waiting.get("value"),
            waiting.get("reason"),
            waiting.get("proposed_by"),
            waiting.get("since"),
        )
        can = bool(waiting.get("can_decide"))
        band = None
    elif decision and decision["status"] == "waiting":
        picks = {int(r["line_no"]): list(r["selected"]) for r in decision.get("supplier_recommendations") or []}
        value, reason, by, since = (
            decision["value_taxable"],
            decision.get("reason"),
            decision.get("proposed_by"),
            decision.get("proposed_at"),
        )
        can = bool(decision.get("can_decide"))
        band = decision.get("rule_words")
    else:
        raise HTTPException(404, "No award of this quotation request is waiting for a decision.")
    chosen, recommended, failed = [], [], []
    chosen_value = Decimal(0)
    rec_value = Decimal(0)
    delivery = {"chosen": "", "rec": ""}
    for line in rfq["comparison"]["lines"]:
        codes = picks.get(line["rfq_line_no"], [])
        for code in codes:
            offer = _offer(rfq, line["rfq_line_no"], code)
            if offer:
                chosen.append(offer["supplier_name"])
                chosen_value += _d(offer["value"]) if len(codes) == 1 else Decimal(0)
                delivery["chosen"] = delivery["chosen"] or str(offer.get("delivery_date") or "")
                failed += _failed_must_haves([offer])
        rec = _offer(rfq, line["rfq_line_no"], str(line.get("recommended") or ""))
        if rec:
            recommended.append(rec["supplier_name"])
            rec_value += _d(rec["value"])
            delivery["rec"] = delivery["rec"] or str(rec.get("delivery_date") or "")
    if len(chosen_value.as_tuple().digits) == 0 or chosen_value == 0:
        chosen_value = _d(value or 0)
    names = " and ".join(dict.fromkeys(chosen)) or str(waiting and waiting.get("suppliers") or "")
    rec_names = " and ".join(dict.fromkeys(recommended))
    gap = chosen_value - rec_value
    facts = [
        fact("Chosen supplier", text=f"{names} · {format_inr(chosen_value)}", sub=f"Delivery {_day_full(delivery['chosen'])}"),
        fact("Recommended supplier", text=f"{rec_names} · {format_inr(rec_value)}", sub=f"Delivery {_day_full(delivery['rec'])}"),
        fact("Difference", money=gap, sub="Chosen is cheaper" if gap < 0 else "Chosen costs more" if gap > 0 else "Same cost",
             tone="good" if gap < 0 else ""),
        fact("Buyer's reason", text=str(reason or "—"), sub=f"{by} · {day(since)}"),
    ]  # fmt: skip
    flags = (
        [flag("amber", "The award is out of date: " + str(waiting["stale"]))]
        if waiting and waiting.get("stale")
        else []
    )
    small = (waiting or {}).get("small") or {}
    if small:
        why = "; ".join([*small.get("always", []), str(small.get("words") or "")]).strip("; ").capitalize()
        why = f"Above the Buyer's limit: {why[0].lower()}{why[1:]}" if why else "Above the Buyer's limit"
    elif failed:
        why = f"The chosen supplier fails a must-have: {failed[0]}"
    else:
        why = band or "The award has too few quotes for the buyer to decide"
    return header("award", ref, ref, f"{ref} · {names} · {format_inr(chosen_value)}", f"Raised by {by} · {day(since)}", why, facts,
                  flags, {"approve": can, "return": False, "reject": can},
                  proposal_id=waiting["proposal_id"] if waiting else None, needs_reason=True,
                  # "Award to recommended instead" under More (owner, 11 Dec): POST /api/rfqs/{no}/award/recommended-instead
                  can_award_recommended=bool(waiting) and can and bool(rec_names) and set(chosen) != set(recommended),
                  chosen_suppliers=sorted({c for codes in picks.values() for c in codes}), failed=failed,
                  name=names, value=str(_d(chosen_value)), rule=None if waiting else (decision or {}).get("rule_label"))  # fmt: skip


def _day_full(value: str) -> str:
    return f"{date.fromisoformat(value[:10]).day} {date.fromisoformat(value[:10]):%b %Y}" if value else "—"


# ---- budget change ----------------------------------------------------------------------------------------------------


def budget_change(db: Session, ctx: routing.TenantContext, ref: str) -> dict[str, Any]:
    p = _proposal(db, ref, "budget.adjust")
    payload = p["payload"]
    frm = payload["from"]
    holder_name = (
        _rows(db, "select c.name, l.name as place from cost_centre c left join location l on l.code = c.location_code "
              "where c.code = :c", c=frm["cost_centre_code"])
        if frm.get("cost_centre_code")
        else _rows(db, "select name, null as place from location where code = :c", c=frm["location_code"])
    )  # fmt: skip
    name = holder_name[0]["name"] if holder_name else frm.get("cost_centre_code") or frm.get("location_code")
    place = holder_name[0]["place"] if holder_name else None
    today = business_today()
    span = budgets.window(db, today)
    code = frm.get("cost_centre_code") or frm["location_code"]
    window = {"c": code, **span.months}
    # the same figures the check and the Budgets page count: the budget from 1 April to the end of the budget period
    # (decision 12), spent in it, and what requests and orders hold
    current = _d(
        _rows(
            db,
            "select coalesce(sum(amount), 0) as a from budget where (cost_centre_code = :c or location_code = :c) and period between :a and :b",
            **window,
        )[0]["a"]
    )
    used = _d(
        _rows(
            db,
            "select coalesce(sum(amount), 0) as a from budget_use where (cost_centre_code = :c or location_code = :c) "
            "and part = 'spent' and period between :a and :b",
            **window,
        )[0]["a"]
    )
    committed = _d(
        _rows(
            db,
            "select coalesce(sum(amount), 0) as a from budget_use where (cost_centre_code = :c or location_code = :c) and part <> 'spent'",
            **window,
        )[0]["a"]
    )
    amount = _d(payload["amount"])
    signed = {"supplement": amount, "return": -amount, "transfer": -amount}[payload["kind"]]
    # orders the budget policy holds until a person accepts them, charged to this budget
    held = _rows(
        db,
        "select distinct p.no, p.total, p.created_at from po p join po_line_allocation a on a.po_no = p.no "
        "where p.hold_proposal_id is not null and p.hold_reason ilike '%budget policy%' "
        "and p.status in ('draft', 'submitted') and (a.cost_centre_code = :c or "
        "exists (select 1 from cost_centre cc where cc.code = a.cost_centre_code and cc.location_code = :c)) "
        "order by p.created_at",
        c=code,
    )
    facts = [
        fact("Cost centre" if frm.get("cost_centre_code") else "Location", text=str(name), sub=place or ""),
        fact("Current budget", money=current, sub=span.label),
        fact("Change requested", money=signed, sub={"supplement": "Added", "return": "Taken off", "transfer": "Moved away"}[payload["kind"]]),
        fact("New total", money=current + signed, sub="After the change"),
    ]  # fmt: skip
    flags = (
        [flag("amber", f"{count(len(held), 'order')} on hold because of it: " + ", ".join(f"{h['no']} · {format_inr(h['total'])}" for h in held))]
        if held
        else []
    )  # fmt: skip
    usage = [
        _usage(label, budget, used, committed)
        for label, budget in (("Now", current), ("After the change", current + signed))
    ]
    can = {"approve": True, "return": False, "reject": True}
    doc = payload.get("number") or f"Proposal {ref}"
    return header("budget_change", ref, doc, f"{doc} · {name} · {format_inr(signed)}",  # no "+" (owner, 11 Dec)
                  f"Raised by {p['asked_by']} · {day(p['created_at'])}", "Raising a budget needs your approval" if signed > 0 else "Changing a budget needs your approval",
                  facts, flags, can, proposal_id=int(ref), reason=payload.get("reason"), holder=frm, usage=usage,
                  held_orders=[{"no": h["no"], "amount": str(h["total"]), "since": str(h["created_at"])[:10]} for h in held],
                  history=[{"at": p["created_at"].isoformat(), "who": p["asked_by"], "what": f"Proposed: {p['summary']}"}],
                  name=str(name or ""), value=str(signed))  # fmt: skip


def _usage(label: str, budget: Decimal, spent: Decimal, committed: Decimal) -> dict[str, str]:
    """One row of a budget's usage: budget, spent, held, what is left and the share used (as the board counts it)."""
    left = budget - spent - committed
    share = (spent + committed) / budget * 100 if budget > 0 else Decimal(0)
    return {"label": label, "budget": str(budget), "spent": str(spent), "committed": str(committed), "available": str(left),
            "used_pct": str(share.quantize(Decimal("0.1")))}  # fmt: skip


# ---- supplier ---------------------------------------------------------------------------------------------------------


def supplier(db: Session, ctx: routing.TenantContext, ref: str) -> dict[str, Any]:
    from p2p.masters import supplier_status  # noqa: PLC0415
    from p2p.masters import suppliers as supplier_masters  # noqa: PLC0415

    rows = _rows(
        db,
        "select s.code, coalesce(nullif(s.trade_name, ''), s.legal_name) as name, s.pan, s.gstin, s.status, "  # noqa: S608
        "(select string_agg(distinct c.name, ', ') from supplier_category sc join item_category c on c.code = sc.category_code "
        " where sc.supplier_code = s.code) as category, "
        "(select count(*) from supplier_document d where d.supplier_code = s.code) as documents, "
        "(select count(*) from supplier_document d where d.supplier_code = s.code and d.verified) as verified, "
        "(select count(*) from supplier_bank_account a where a.supplier_code = s.code and a.verified) as bank_verified, "
        "(select string_agg(distinct coalesce(nullif(o.trade_name, ''), o.legal_name), ', ') from supplier_bank_account a "
        " join supplier_bank_account b on b.account_no = a.account_no and b.supplier_code <> a.supplier_code "
        " join supplier o on o.code = b.supplier_code where a.supplier_code = s.code and nullif(trim(a.account_no), '') is not null"
        " and " + supplier_masters.not_rejected("o.code") + ") as shared_bank "
        "from supplier s where s.code = :c",
        c=ref,
    )
    if not rows:
        raise HTTPException(404, "There is no such supplier.")
    s = rows[0]
    reasons = supplier_status.activation_reasons(db, ref, business_today())
    complete = s["documents"] > 0 and s["documents"] == s["verified"]
    bank = s["bank_verified"] > 0
    facts = [
        fact("Supplier", text=s["name"], sub=s["category"] or ""),
        fact("Status", text=str(s["status"]).replace("_", " ").capitalize()),
        fact("Documents complete", text="Yes" if complete else "No", sub=f"{s['verified']} of {s['documents']} verified", tone="" if complete else "bad"),
        fact("Bank verified", text="Yes" if bank else "No", sub="" if bank else "Account not verified", tone="" if bank else "bad"),
    ]  # fmt: skip
    flags = [flag("red", r) for r in reasons]
    if s["shared_bank"]:
        flags.append(flag("red", f"Bank account is shared with {s['shared_bank']}"))
    from p2p.masters import onboarding_checks  # noqa: PLC0415

    flags += [flag("red", why) for why in onboarding_checks.flags(db, ref)]  # only a real risk is listed
    checker = supplier_status.checked_identity(db, ref, ctx.user_id)
    if checker:
        flags.append(flag("red", supplier_status.CHECKER_ACTIVATES))
    activates = supplier_status.can_activate(db, ctx.user_id)
    ready = not reasons and not s["shared_bank"] and activates and not checker
    return header("supplier", ref, ref, f"{ref} · {s['name']}", "A new supplier", "A new supplier needs approval before its first order",
                  facts, flags, {"approve": ready, "return": False, "reject": False},
                  checks=[{"label": "PAN", "pass": bool(s["pan"]) and not any("PAN" in r for r in reasons)},
                          {"label": "GSTIN", "pass": bool(s["gstin"]) and not any("GST" in r for r in reasons)},
                          {"label": "Bank account", "pass": bank and not s["shared_bank"]}],
                  blocked=bool(s["shared_bank"]), supplier_code=ref, needs_reason=True, documents=_documents(db, ref))  # fmt: skip


def _documents(db: Session, code: str) -> list[dict[str, Any]]:

    return [
        {
            "type": r["doc_type"],
            "number": r["number"],
            "verified": bool(r["verified"]),
            "expires_on": str(r["expires_on"] or ""),
        }
        for r in _rows(
            db,
            "select doc_type, number, verified, expires_on from supplier_document where supplier_code = :c order by doc_type, id",
            c=code,
        )
    ]


# ---- stock check ------------------------------------------------------------------------------------------------------


def stock_check(db: Session, ctx: routing.TenantContext, ref: str) -> dict[str, Any]:
    from p2p.requests import stock_check as checks  # noqa: PLC0415

    c = checks.detail(db, ref)
    if c is None:
        raise HTTPException(404, "There is no such stock check.")
    lines = c["lines"]
    short = [ln for ln in lines if _d(ln["uncovered"]) > 0]
    first = min((ln["need_by"] for ln in short if ln.get("need_by")), default=None)
    today = business_today()
    facts = [
        fact("Production order" if c.get("order_no") else "Request", text=str(c.get("order_no") or c["mr_no"]), sub=str(c.get("product_name") or "")),
        fact("Items short", text=f"{len(short)} of {len(lines)}", tone="warn" if short else ""),
        fact("Due date", when=first, sub=str(c.get("location_name") or "")),
    ]  # fmt: skip
    flags: list[Flag] = []
    if first and (date.fromisoformat(str(first)[:10]) - today).days <= PRODUCTION_SOON_DAYS and short:
        gap = (date.fromisoformat(str(first)[:10]) - today).days
        flags.append(
            flag(
                "amber",
                f"Shortfall holds up {c.get('order_no') or c['mr_no']}: needed {day(first)}, "
                + (f"{count(gap, 'day')} away" if gap > 0 else "already due"),
            )
        )
    can = {
        "approve": c["status"] == "proposed",
        "return": c["status"] == "proposed",
        "reject": c["status"] == "proposed",
    }
    return header("stock_check", ref, ref, f"{ref} · Stock check for {c.get('order_no') or c['mr_no']}", "Checked by the store",
                  "Stock set aside for a production order, and the shortfall to buy", facts, flags, can,
                  history=[{"at": str(c["created_at"]), "who": "Store" if c.get("trigger") == "manual" else "Automated action", "what": "Stock checked against the order and the shortfall worked out"}])  # fmt: skip


# ---- any other proposal -----------------------------------------------------------------------------------------------


def _proposal(db: Session, ref: str, action: str | None = None) -> dict[str, Any]:
    rows = _rows(
        db,
        "select p.id, p.action, p.summary, p.payload, p.value, p.created_at, p.status, "
        "case when p.proposed_by_type = 'user' then coalesce(o.name, u.display_name) else 'an agent' end as asked_by "
        "from proposal p left join org_user o on p.proposed_by_type = 'user' and o.code = p.proposed_by_id "
        "left join user_profile u on p.proposed_by_type = 'user' "
        "and u.user_id = case when p.proposed_by_id ~ '^[0-9]{1,9}$' then cast(p.proposed_by_id as integer) end "
        "where p.id = :i and p.status = 'pending'",
        i=int(ref) if ref.isdigit() else -1,
    )
    if not rows or (action and rows[0]["action"] != action):
        raise HTTPException(404, "This decision is not waiting for you.")
    return rows[0]


def proposal(db: Session, ctx: routing.TenantContext, ref: str, label: str = "Change") -> dict[str, Any]:
    p = _proposal(db, ref)
    facts = [
        fact("Proposed by", text=p["asked_by"] or "", sub=day(p["created_at"])),
        fact("Value", money=p["value"]) if p["value"] is not None else fact("Value", text="—"),
    ]
    return header("proposal", ref, f"Proposal {ref}", f"Proposal {ref} · {label}", f"Raised by {p['asked_by']} · {day(p['created_at'])}",
                  "This change needs your approval", facts, [], {"approve": True, "return": False, "reject": True},
                  proposal_id=int(ref), summary=p["summary"], action=p["action"])  # fmt: skip


BUILDERS = {
    inbox.REQUISITION: requisition,
    inbox.PURCHASE_ORDER: purchase_order,
    inbox.AWARD: award,
    inbox.BUDGET_CHANGE: budget_change,
    inbox.SUPPLIER: supplier,
    inbox.STOCK_CHECK: stock_check,
}


def decision(db: Session, ctx: routing.TenantContext, type_key: str, ref: str) -> dict[str, Any]:
    """The header of the decision, with its place in this person's list. 404 when it is not waiting for them."""
    rows = inbox.entries(db, ctx)
    index = next((i for i, r in enumerate(rows) if r["type"] == type_key and r["ref"] == ref), None)
    if index is None:
        raise HTTPException(404, "This decision is not waiting for you.")
    row = rows[index]
    build = BUILDERS.get(type_key)
    page = build(db, ctx, ref) if build else proposal(db, ctx, ref, str(row["type_label"]))
    others = rows[index + 1 :] + rows[:index]
    page.update(type_label=row["type_label"], position=index + 1, of=len(rows), next=others[0]["href"] if others else None,
                kind=row["kind"], proposal_id=page.get("proposal_id") or row.get("proposal_id"))  # fmt: skip
    return page
