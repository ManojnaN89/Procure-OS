"""The Negotiation tab of an RFQ (owner, 12 Dec): the price map of every item, the four boxes and the rounds.

Reads only. Prices are per unit, net (after discount, without freight or packing: the basis of the last price paid), before GST. Every figure
is worked out in formulas/negotiation.py; nothing here is typed into a screen. A quote's "first" price is its first
revision, "now" the latest revision the comparison uses.
"""

from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.formulas import negotiation as figures
from p2p.formulas.calendar import IST
from p2p.formulas.money import round_money
from p2p.formulas.orders import net_unit_price
from p2p.formulas.scope import Scope
from p2p.orders import quotes
from p2p.sourcing import negotiation_review, negotiations, price_history, price_review

ASKING = ("pending", "needs_person")
ANSWERED = ("accept", "revise", "decline")


def setting(db: Session, key: str) -> str | None:
    value = db.execute(text("select value from org_setting where key = :k"), {"k": key}).scalar()
    return None if value in (None, "") else str(value)


def money_setting(db: Session, key: str, default: str) -> Decimal:
    try:
        return Decimal(setting(db, key) or default)
    except ArithmeticError:
        return Decimal(default)


def tolerance_pct(db: Session) -> Decimal:
    return figures.tolerance(setting(db, "negotiation_tolerance_pct"))


def walk_away_pct(db: Session) -> Decimal:
    return figures.walk_away_pct(setting(db, "negotiation_walk_away_pct"))


def last_paid_max_days(db: Session) -> int:
    return figures.last_paid_max_days(setting(db, "negotiation_last_paid_max_days"))


def _s(value: Decimal | None) -> str | None:
    return None if value is None else str(round_money(value))


def _p(value: Decimal | None) -> str | None:
    """A percent as figures.pct_of made it: one place."""
    return None if value is None else str(value.quantize(figures.ONE_PLACE))


def net_by_line(db: Session, quote_no: str, qty_by_line: dict[int, Decimal]) -> dict[int, Decimal]:
    """A quote's net unit price per RFQ line: after its discount, without freight or packing."""
    return {
        r["rfq_line_no"]: figures.net_unit(
            round_money(qty_by_line[r["rfq_line_no"]] * net_unit_price(r["unit_price"], r["discount_pct"])),
            qty_by_line[r["rfq_line_no"]],
        )
        for r in db.execute(
            text("select rfq_line_no, unit_price, discount_pct from quote_line where quote_no = :q"),
            {"q": quote_no},
        ).mappings()
        if r["rfq_line_no"] in qty_by_line
    }


def _short(name: str) -> str:
    return name.split()[0] if name.split() else name


def _first_quotes(db: Session, no: str, qty: dict[int, Decimal]) -> dict[tuple[str, int], Decimal]:
    """The first revision's net price of every supplier that revised its quote."""
    out: dict[tuple[str, int], Decimal] = {}
    for quote_no, supplier in db.execute(
        text(
            "select q.no, q.supplier_code from quote q where q.rfq_no = :n and q.revision = 1 and exists "
            "(select 1 from quote x where x.rfq_no = q.rfq_no and x.supplier_code = q.supplier_code and x.revision > 1)"
        ),
        {"n": no},
    ):
        for line, price in net_by_line(db, quote_no, qty).items():
            out[(supplier, line)] = price
    return out


def _answers(db: Session, no: str, today: date) -> dict[tuple[str, int], dict[str, Any]]:
    """The latest counter-offer that asked a supplier about a line."""
    out: dict[tuple[str, int], dict[str, Any]] = {}
    for row in negotiations.history(db, no, today):
        for line in row["targets"]:
            out[(row["supplier"], int(line))] = row
    return out


def _all_answers(history: list[dict[str, Any]]) -> dict[tuple[str, int], list[dict[str, Any]]]:
    out: dict[tuple[str, int], list[dict[str, Any]]] = {}
    for row in history:
        for line in row["targets"]:
            out.setdefault((row["supplier"], int(line)), []).append(row)
    return out


def _lane_status(revision: int, asked: dict[str, Any] | None, moved: bool) -> str:
    if asked is None:
        return "Revised quote" if revision > 1 and moved else "First quote"  # a revision of another item only
    n = asked["round"]
    return {
        "pending": f"Asked in round {n}",
        "expired": f"No answer to round {n}",
        "decline": f"Kept its price in round {n}",
        "review": f"Answer to review, round {n}",
        "rejected": f"Answer not accepted, round {n}",
    }.get(asked["status"], f"Revised in round {n}" if moved else f"Kept its price in round {n}")


def _by_round(answers: list[dict[str, Any]], line_no: int) -> dict[str, Any]:
    """What a supplier's price on this line was after each round it was asked in (the standing price when it kept it),
    and the price of an answer the buyer still has to decide on."""
    rounds: dict[str, str] = {}
    held: dict[str, Any] | None = None
    key = str(line_no)
    for row in sorted(answers, key=lambda r: r["round"]):
        if row["status"] in ("review", "rejected"):
            price = (row["proposed_terms"] or {}).get("prices", {}).get(key)
            if row["status"] == "review" and price is not None:
                held = {"round": row["round"], "price": price}
            continue
        price = (
            row["response_prices"]
            if row["response_quote_no"]
            else row["base_prices"]
            if row["status"] == "decline"
            else {}
        ).get(key)
        if price is not None:
            rounds[str(row["round"])] = price
    return {"by_round": rounds, "held": held}


def _lane(  # noqa: PLR0913 - one lane of the map
    o: quotes.Offer, line: quotes.LineComparison, first: Decimal | None, plan: figures.Plan | None,
    asked: dict[str, Any] | None, valid_until: date | None, today: date, answers: list[dict[str, Any]],
) -> dict[str, Any]:  # fmt: skip
    now = figures.net_unit(o.value, line.qty)
    expired = valid_until is not None and valid_until < today
    reason = None
    if not (o.compliant and o.counts) or o.partial:
        reason = (
            "Quote expired" if expired else o.why_not or ("Part of the quantity only" if o.partial else "Not usable")
        )
    moved = figures.move(first, now, line.qty) if first is not None and first != now else None
    gap = figures.standing(now, plan.target, line.qty) if plan and reason is None else None
    left = figures.days_left(valid_until, today)
    return {
        "supplier": o.supplier_code, "name": o.supplier_name, "short": _short(o.supplier_name), "quote_no": o.quote_no,
        "eligible": reason is None, "reason": reason, "now": _s(now), "first": _s(first) if moved else None,
        "moved": {"delta": _s(moved.delta), "pct": _p(moved.pct), "value": _s(moved.value)} if moved else None,
        "gap": {"gap": _s(gap.gap), "pct": _p(gap.gap_pct), "value": _s(gap.gap_value)} if gap else None,
        "valid_until": valid_until.isoformat() if valid_until else None, "days_left": left,
        "status": _lane_status(o.revision, asked, moved is not None),
        "inside": plan is not None and reason is None and now <= plan.target, "outcome": None,
        "asked_before": asked is not None, "tick": False, **_by_round(answers, line.rfq_line_no),
    }  # fmt: skip


def _offer_net(o: quotes.Offer, qty: Decimal) -> Decimal:
    """An offer's net price a unit; a part-quantity offer over the quantity it offers."""
    if o.qty_offered is None:
        return figures.net_unit(o.value, qty)
    return figures.net_unit(round_money(o.qty_offered * o.net_price), o.qty_offered)


def _markets(db: Session, line: quotes.LineComparison, ctx: dict[str, Any]) -> list[figures.Reference]:
    """The lowest counting market benchmark of the item (verified, fresh, in the region, in the line's unit), as the
    negotiation brief reads it (sourcing/notes.py): none without a price threshold rule or with too few sources."""
    rule = ctx["rule"]
    if rule is None or not line.item_code or not line.uom:
        return []
    found = price_review.counting_markets(
        db, line.item_code, line.uom, Scope.of([ctx["location"]]), ctx["today"], rule.evidence_max_age_days
    )
    if not found.prices or len(found.prices) < rule.min_sources:
        return []
    price, d = min(found.prices, key=lambda p: (p[0], int(p[1]["id"])))
    return [
        figures.Reference("market", price, date.fromisoformat(d["effective_date"]), str(d["source_name"]), int(d["id"]))
    ]


def _candidates(
    db: Session, line: quotes.LineComparison, ctx: dict[str, Any], paid: price_history.LastPaid | None,
    best_supplier: str | None,
) -> list[figures.Reference]:  # fmt: skip
    """N-a: the last price paid, the market, and the best quote that passed the must-haves from a supplier other than
    the one holding the best offer (a quote still valid; it may be one that cannot be awarded, such as part of the
    quantity or a supplier not yet cleared, which is how it can be below the best offer)."""
    out = [figures.Reference("last_paid", paid.price, paid.on, paid.po_no)] if paid else []
    out += _markets(db, line, ctx)
    others = [
        (_offer_net(o, line.qty), o)
        for o in line.offers
        if o.compliant and o.supplier_code != best_supplier
        and not (ctx["valid"].get(o.quote_no) and ctx["valid"][o.quote_no] < ctx["today"])
    ]  # fmt: skip
    if others:
        price, o = min(others, key=lambda p: (p[0], p[1].supplier_code))
        out.append(figures.Reference("quote", price, None, o.supplier_name, code=o.supplier_code))
    return out


def _basis(p: figures.Plan) -> dict[str, Any] | None:
    """What set the target: the order and its day, the benchmark's source and day, or the supplier."""
    b = p.basis
    if b is None:
        return None
    ref: dict[str, Any] = {"price": _s(b.price), "on": b.on.isoformat() if b.on else None}
    if b.kind == "last_paid":
        ref["po_no"] = b.ref
    elif b.kind == "cost_recipe":
        ref["source"] = b.ref
    elif b.kind == "market":
        ref |= {"source": b.ref, "benchmark_id": b.ref_id}
    else:
        ref |= {"supplier": b.code, "name": b.ref}
    return ref


def _item(  # noqa: PLR0913
    db: Session, comp: quotes.Comparison, line: quotes.LineComparison, ctx: dict[str, Any],
) -> dict[str, Any]:  # fmt: skip
    today: date = ctx["today"]
    valid = ctx["valid"]
    firsts = ctx["firsts"]
    asked = ctx["asked"]
    answered = ctx["answered"]
    paid = price_history.last_paid_at(db, line.item_code, ctx["location"], line.uom, today) if line.item_code else None
    probe = [
        (o, figures.net_unit(o.value, line.qty)) for o in line.offers if o.compliant and o.counts and not o.partial
    ]
    leader = min(probe, key=lambda p: (p[1], p[0].supplier_code), default=None)
    best = leader[1] if leader else None
    chosen = ctx["chosen"].get(line.rfq_line_no)
    plan = (
        figures.plan(
            best, ctx["tolerance"], _candidates(db, line, ctx, paid, leader[0].supplier_code if leader else None),
            walk_pct=ctx["walk_pct"],
            chosen=chosen["price"] if chosen else None,
            taken=ctx["taken"].get(line.rfq_line_no),
        )
        if best is not None
        else None
    )  # fmt: skip
    above = bool(plan and figures.above_target(plan))
    once = plan is None or plan.ask is None  # never bought here: it always has its one best-and-final ask
    open_ = best is not None if once else above
    lanes = [
        _lane(o, line, firsts.get((o.supplier_code, line.rfq_line_no)), plan, asked.get((o.supplier_code, line.rfq_line_no)),
              valid.get(o.quote_no), today, answered.get((o.supplier_code, line.rfq_line_no), []))
        for o in sorted(line.offers, key=lambda x: (x.supplier_name, x.supplier_code))
    ]  # fmt: skip
    lanes.sort(key=lambda lane: (not lane["eligible"], Decimal(lane["now"]), lane["supplier"]))  # the lowest net first
    eligible = [lane for lane in lanes if lane["eligible"]]
    ask = min(eligible, key=lambda lane: (Decimal(lane["now"]), lane["supplier"]), default=None)
    if ask:
        ask["is_ask"] = True
    # a message to a supplier lists the items it is ticked for: the lead and the next two cheapest that replied
    ticked = set(figures.default_ticks([(lane["supplier"], Decimal(lane["now"])) for lane in eligible]))
    for lane in eligible:
        lane["tick"] = lane["supplier"] in ticked
    # who a new draft goes to: the lowest net quote that is not waiting to answer; an item that goes straight to its
    # best-and-final ask is asked of a supplier only once
    free = next(
        (
            lane
            for lane in eligible
            if not lane["status"].startswith("Asked in round") and not (once and lane["asked_before"])
        ),
        None,
    )
    for lane in lanes:
        lane.setdefault("is_ask", False)
    if plan:
        # an item never bought has one best-and-final ask: whatever round it was asked in is its final round
        rows = ctx["rows_by_line" if once else "final_rows"].get(line.rfq_line_no, [])
        _outcomes(eligible, plan, rows, asked, line.rfq_line_no)
    for supplier, name in ctx["checking"].items():
        if supplier not in {lane["supplier"] for lane in lanes}:
            lanes.append({"supplier": supplier, "name": name, "short": _short(name), "eligible": False,
                          "reason": "Reply to check", "now": None, "first": None, "moved": None, "gap": None,
                          "valid_until": None, "days_left": None, "status": "Reply to check", "is_ask": False,
                          "inside": False, "outcome": None, "asked_before": False, "tick": False})  # fmt: skip
    value = round_money((best or Decimal(0)) * line.qty)
    item: dict[str, Any] = {
        "line": line.rfq_line_no, "name": line.name, "qty": f"{line.qty.normalize():f}", "uom": line.uom,
        "item_code": line.item_code, "abc_class": ctx["abc"].get(line.item_code or ""), "value": _s(value),
        "last_paid": _last_paid(paid, today, ctx["paid_max_days"]),
        "plan": None, "open": open_, "above_target": above, "awarded": bool(line.awarded), "lanes": lanes,
        "ask_supplier": free["supplier"] if free else None,
    }  # fmt: skip
    if plan:
        item["plan"] = {
            "ask": _s(plan.ask),
            "target": _s(plan.target),
            "target_basis": plan.basis.kind if plan.basis else None,
            "basis_ref": _basis(plan),
            "walk_away": _s(plan.walk_away),
            "walk_default": _s(plan.default_walk_away),
            "best": _s(plan.best),
            "walk_away_set": _walk_set(chosen, plan, ctx["names"]),
            "above_pct": _p(figures.pct_of(plan.best - plan.target, plan.target)) if above else None,
            "saving_at_target": _s(figures.saving_at_target(plan, line.qty)),
            "saving_at_ask": _s(figures.saving_at_ask(plan, line.qty)),
            "against_last_paid_pct": _p(figures.pct_of(plan.best - plan.ask, plan.ask)) if plan.ask else None,
        }
    item["_figures"] = figures.ItemFigures(line.qty, plan) if plan else None
    return item


def _last_paid(paid: price_history.LastPaid | None, today: date, max_days: int) -> dict[str, Any] | None:
    """The last price paid, with its age: `aged` only warns (the price is not changed)."""
    if paid is None:
        return None
    age = figures.last_paid_age(paid.on, today)
    return {"price": _s(paid.price), "po_no": paid.po_no, "on": paid.on.isoformat(), "age_days": age,
            "aged": figures.aged(age, max_days), "max_days": max_days}  # fmt: skip


def _walk_set(chosen: dict[str, Any] | None, plan: figures.Plan, names: dict[str, str]) -> dict[str, Any] | None:
    """The buyer's walk-away while it is the one in force (a target that rose past it brings the default back)."""
    if chosen is None or not plan.buyer_set:
        return None
    return {
        "price": _s(chosen["price"]), "reason": chosen["reason"], "by": names.get(chosen["set_by"], ""),
        "on": chosen["set_at"].astimezone(IST).date().isoformat(),
    }  # fmt: skip


def _outcomes(eligible: list[dict[str, Any]], plan: figures.Plan, final: list[dict[str, Any]],
              asked: dict[tuple[str, int], dict[str, Any]], line: int) -> None:  # fmt: skip
    """After the final round, what each supplier's latest net price comes to (formulas/negotiation.py `outcome`):
    on a lane whose supplier answered it, and on every lane once nothing of the round is still waiting."""
    if not final:
        return
    settled = not any(row["status"] in ("pending", "review") for row in final)
    for lane in eligible:
        row = asked.get((lane["supplier"], line))
        answered = row is not None and row in final and row["status"] in ANSWERED
        if not (settled or answered):
            continue
        kind = figures.outcome(Decimal(lane["now"]), plan.target, plan.walk_away)
        next_ = None
        if kind == "drop":
            found = figures.next_supplier([(o["supplier"], Decimal(o["now"])) for o in eligible if o is not lane])
            other = next((o for o in eligible if found and o["supplier"] == found[0]), None)
            next_ = {"supplier": other["supplier"], "short": other["short"], "now": other["now"]} if other else None
        lane["outcome"] = {"kind": kind, "label": figures.OUTCOMES[kind], "next": next_}


def chosen_walk_aways(db: Session, no: str) -> dict[int, dict[str, Any]]:
    """The latest walk-away the buyer set on each line of the RFQ."""
    return {
        int(r["rfq_line_no"]): dict(r)
        for r in db.execute(
            text(
                "select distinct on (rfq_line_no) rfq_line_no, price, reason, set_by, set_at from rfq_walk_away "
                "where rfq_no = :n order by rfq_line_no, id desc"
            ),
            {"n": no},
        ).mappings()
    }


def taken_targets(db: Session, no: str) -> dict[int, figures.Taken]:
    """The target and walk-away the buyer last took from a cost recipe on each line (the Use suggestion button): they
    are the line's target and default walk-away from then on, in the page, the rounds' asks and the award's gate."""
    return {
        int(r["rfq_line_no"]): figures.Taken(r["target"], r["walk_away"], r["applied_at"].astimezone(IST).date())
        for r in db.execute(
            text(
                "select distinct on (rfq_line_no) rfq_line_no, target, walk_away, applied_at from rfq_cost_target "
                "where rfq_no = :n order by rfq_line_no, id desc"
            ),
            {"n": no},
        ).mappings()
    }


def _setters(db: Session, lowered: dict[int, dict[str, Any]]) -> dict[str, str]:
    ids = {
        int(str(r["set_by"]).removeprefix("user:")) for r in lowered.values() if str(r["set_by"]).startswith("user:")
    }
    if not ids:
        return {}
    return {
        f"user:{u}": str(n)
        for u, n in db.execute(
            text("select user_id, display_name from user_profile where user_id = any(:u)"), {"u": list(ids)}
        )
    }


def _day(value: Any) -> str:
    return f"{value.day} {value:%b}" if value else ""


def _answer(row: dict[str, Any]) -> str:
    quote = str(row["response_quote_no"] or "").rpartition("-")[2]
    held = row["proposed_terms"] or {}
    what = "higher price" if held.get("rises") else "answer" if held.get("unverified") else "terms"
    return {
        "accept": f"Accepted the ask · quote {quote}", "revise": f"Revised · quote {quote}",
        "decline": "Kept its price", "pending": "Waiting", "expired": "No answer",
        "review": f"Revised · {what} for you to decide", "rejected": f"Revised · {what} not accepted",
    }[row["status"]]  # fmt: skip


def _held_terms(row: dict[str, Any]) -> dict[str, Any] | None:
    """The delivery and payment terms a supplier asked for in its revise, for the buyer to decide on."""
    held = row["proposed_terms"]
    if held is None:
        return None
    return {"words": negotiation_review.terms_words(held), "decision": row["terms_decision"],
            "prices": {k: v for k, v in held["prices"].items()}, "needs_reason": bool(held.get("rises"))}  # fmt: skip


def _round_rows(db: Session, no: str, qty: dict[int, Decimal], history: list[dict[str, Any]],
                names: dict[str, str], *, can_record: bool) -> list[dict[str, Any]]:  # fmt: skip
    base = {
        r[0]: r[1]
        for r in db.execute(text("select id, base_quote_no from rfq_counter_offer where rfq_no = :n"), {"n": no})
    }
    rows = []
    for row in history:
        moved, total = 0, Decimal(0)
        if row["response_quote_no"]:
            asked = {int(k): qty[int(k)] for k in row["targets"] if int(k) in qty}
            before = net_by_line(db, base[row["id"]], asked)
            after = net_by_line(db, row["response_quote_no"], asked)
            for line, now in after.items():
                if line in before and before[line] != now:
                    moved += 1
                    total += (now - before[line]) * qty[line]
        rows.append({
            "round": row["round"], "supplier": row["supplier"], "name": names.get(row["supplier"], row["supplier"]),
            "sent": _day(row["sent_at"].astimezone(IST).date() if row["sent_at"] else None),
            "answered": _day(row["responded_at"].astimezone(IST).date() if row["responded_at"] else None),
            "answer": _answer(row), "status": row["status"], "asked": len(row["targets"]), "moved": moved,
            "moved_value": _s(total) if moved else None, "id": row["id"], "reply_by": row["reply_by"].isoformat(),
            "lines": [int(k) for k in row["targets"]],
            "terms": _held_terms(row), "can_decide": can_record and row["status"] == "review",
            "can_record_late": can_record and row["status"] in ("expired", "pending"),  # the buyer may key it in
        })  # fmt: skip
    return rows


def _steps(rows: list[dict[str, Any]], quoted: int, invited: int, first_on: date | None, next_round: int, limit: int,
           can_send: bool) -> list[dict[str, str]]:  # fmt: skip
    steps = [
        {
            "label": "First quotes",
            "state": "done" if quoted >= invited else "part",
            "detail": f"{_day(first_on)} · {quoted} of {invited} in" if first_on else f"{quoted} of {invited} in",
        }
    ]
    for n in range(1, limit + 1):
        mine = [r for r in rows if r["round"] == n]
        last = " · Last round" if n == limit else ""
        if mine:
            sent = mine[0]["sent"]
            waiting = [r for r in mine if r["status"] in ("pending", "review")]
            moved = sum(1 for r in mine if r["moved"])
            detail = (
                f"Sent {sent} · waiting for {len(waiting)}"
                if waiting
                else (f"Sent {sent} · {moved} of {len(mine)} moved")
            )
            steps.append({"label": f"Round {n}", "state": "now" if waiting else "done", "detail": detail})
        elif n == next_round and can_send:
            steps.append({"label": f"Round {n}", "state": "now", "detail": f"To draft · with you{last}"})
        else:
            steps.append({"label": f"Round {n}", "state": "todo", "detail": last.removeprefix(" · ")})
    return steps


def build(db: Session, no: str, today: date, *, can_send: bool) -> dict[str, Any]:
    rfq = (
        db.execute(
            text("select status, delivery_location, request_no, due_date, category_code from rfq where no = :n"),
            {"n": no},
        )
        .mappings()
        .one()
    )
    comp = quotes.comparison(db, no, today)
    location = (
        rfq["delivery_location"]
        or db.execute(text("select ship_to_location from request where no = :n"), {"n": rfq["request_no"]}).scalar()
    )
    qty = {ln.rfq_line_no: ln.qty for ln in comp.lines}
    valid = {
        r[0]: r[1] for r in db.execute(text("select no, valid_until from quote where rfq_no = :n"), {"n": no}).all()
    }
    codes = [ln.item_code for ln in comp.lines if ln.item_code]
    abc: dict[str, str | None] = (
        dict(db.execute(text("select code, abc_class from item where code = any(:c)"), {"c": codes}).all())
        if codes
        else {}
    )
    checking = {
        str(r[0]): str(r[1])
        for r in db.execute(
            text(
                "select distinct d.supplier_code, coalesce(s.trade_name, s.legal_name) from quote_draft d "
                "join supplier s on s.code = d.supplier_code where d.rfq_no = :n and d.status = any(:s)"
            ),
            {"n": no, "s": list(ASKING)},
        )
    }
    tolerance = tolerance_pct(db)
    try:
        rule: Any = price_review.rule_for(db, rfq["category_code"], today)
    except price_review.ReviewError:
        rule = None  # no market reference without the rule that says which benchmarks count
    chosen = chosen_walk_aways(db, no)
    history = negotiations.history(db, no, today)
    limit = negotiations.round_limit(db)
    final_rows: dict[int, list[dict[str, Any]]] = {}
    rows_by_line: dict[int, list[dict[str, Any]]] = {}
    for row in history:
        for line_no in row["targets"]:
            rows_by_line.setdefault(int(line_no), []).append(row)
            if row["final_round"] or row["round"] >= limit:  # the round marked best and final, or the last one allowed
                final_rows.setdefault(int(line_no), []).append(row)
    ctx = {
        "rule": rule,
        "chosen": chosen,
        "taken": taken_targets(db, no),
        "names": _setters(db, chosen),
        "walk_pct": walk_away_pct(db),
        "final_rows": final_rows,
        "rows_by_line": rows_by_line,
        "today": today,
        "location": location,
        "valid": valid,
        "firsts": _first_quotes(db, no, qty),
        "asked": _answers(db, no, today),
        "answered": _all_answers(history),
        "tolerance": tolerance,
        "paid_max_days": last_paid_max_days(db),
        "abc": abc,
        "checking": checking,
    }
    items = [_item(db, comp, line, ctx) for line in comp.lines if line.offers]
    open_items = [i["_figures"] for i in items if i["_figures"] is not None]
    tile = figures.tiles(open_items)
    rfq_value = sum((Decimal(i["value"]) for i in items), Decimal(0))
    rfq_min = money_setting(db, "negotiation_rfq_value", "500000")
    line_min = money_setting(db, "negotiation_line_value", "50000")
    for item in items:
        item["suggested"] = bool(
            (item["plan"] or item["open"])
            and figures.suggested(
                rfq_value=rfq_value, line_value=Decimal(item["value"]), abc_class=item["abc_class"],
                rfq_min=rfq_min, line_min=line_min,
            )
        )  # fmt: skip
        if not (item["suggested"] and item["open"] and not item["awarded"]):  # nothing to ask: nothing is ticked
            for lane in item["lanes"]:
                lane["tick"] = False
    summary = negotiations.summary(db, comp, rfq["status"], today, can_send=can_send)
    moved_total, moved_items = Decimal(0), set()
    for item in items:
        for lane in item["lanes"]:
            if lane["moved"]:
                moved_total += Decimal(lane["moved"]["value"])
                moved_items.add(item["line"])
    names = {o.supplier_code: o.supplier_name for ln in comp.lines for o in ln.offers}
    round_rows = _round_rows(db, no, qty, history, names, can_record=can_send and rfq["status"] == "sent")
    first_on = db.execute(
        text("select min(received_on) from quote where rfq_no = :n and revision = 1"), {"n": no}
    ).scalar()
    answered = sorted({row["round"] for row in history if row["status"] in ("accept", "revise", "decline")})
    sent = rfq["status"] == "sent"
    final_next = summary["next_round"] >= summary["limit"]
    for item in items:
        fig = item.pop("_figures")
        got = figures.round_ask(fig.plan if fig else None, final_next)
        item["ask"] = {"kind": got.kind, "price": _s(got.price)}
        item["can_draft"] = bool(can_send and sent and item["suggested"] and item["open"] and not item["awarded"]
                                 and item["ask_supplier"] and summary["next_round"] <= summary["limit"])  # fmt: skip
    return {
        "rfq": no,
        "status": rfq["status"],
        "can_send": can_send,
        "tolerance_pct": _s(tolerance),
        "suggested": any(i["suggested"] for i in items),
        "items": items,
        "tiles": {
            "best_offers": _s(tile.best_offers),
            "at_target": _s(tile.at_target),
            "saving_at_target": _s(tile.saving_at_target),
            "above_target_pct": _p(tile.above_target_pct),
            "open_lines": [i["line"] for i in items if i["above_target"]],
            "moved": _s(moved_total) if moved_items else None,
            "moved_items": len(moved_items),
            "moved_round": answered[-1] if answered else None,
        },
        "rounds": {
            "limit": summary["limit"],
            "next_round": summary["next_round"],
            "can_send": summary["can_send"],
            "steps": _steps(
                round_rows,
                comp.quotes_received,
                comp.invited,
                first_on,
                summary["next_round"],
                summary["limit"],
                summary["can_send"],
            ),
            "rows": round_rows,
        },
    }
