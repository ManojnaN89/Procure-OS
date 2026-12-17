"""The Buyer board: approved demand to buy, quotes to award, orders the supplier has not accepted, supply at risk."""

from collections import defaultdict
from datetime import timedelta
from decimal import Decimal
from typing import Any

from p2p.formulas import boards as rules
from p2p.formulas.kpis import working_days_between
from p2p.formulas.quantities import unit_totals
from p2p.formulas.words import count
from p2p.mrp import buy_preview
from p2p.orders import contracts, presentation
from p2p.platform.boards import supply
from p2p.platform.boards.common import SUPPLIER, Env, Row, day, inr, joined, kpi, rec, supplier_name
from p2p.platform.permissions import can
from p2p.platform.read_memo import reading_once
from p2p.platform.rows import rows as _rows
from p2p.sourcing import combine_action
from p2p.sourcing import route as buying_route

RFQS = "#/purchasing-workbench/rfqs"
ORDERS = "#/purchasing-workbench/purchase-orders"
TO_BUY = "#/purchasing-workbench/requisitions?tab=to_buy"
BUY_READ = ("rfq.create", "po.create")
SUPPLY_WEEKS = 5
RENEWAL_DAYS = 60
CENT = Decimal("0.01")


def lines_to_buy(env: Env) -> list[dict[str, Any]]:
    """Approved request lines waiting for sourcing, within the buyer’s scope."""
    rows = _rows(
        env.db,
        """
        select l.request_no, l.line_no, coalesce(i.name, l.free_text, l.item_code) as name,
               round(l.qty * l.est_price, 2) as value, coalesce(b.name, 'Buyer') as owner,
               coalesce(l.need_by, r.need_by) as need_by, i.default_lead_days, r.ship_to_location, r.department_code,
               r.decided_at, l.item_code, l.qty, l.uom, l.est_price, i.standard_price, r.priority,
               coalesce(nullif(l.category_code, ''), i.category_code) as category,
               coalesce(l.delivery_location, r.ship_to_location) as delivery_location
        from request_line l join request r on r.no = l.request_no left join item i on i.code = l.item_code
        left join item_category c on c.code = coalesce(nullif(l.category_code, ''), i.category_code)
        left join org_user b on b.code = c.buyer_user and b.active
        where r.status = 'approved' and l.status = 'open' and not exists (
            select 1 from sourcing_decision d where d.request_no = l.request_no and d.line_no = l.line_no)
        order by coalesce(l.need_by, r.need_by), l.request_no, l.line_no
        """,
    )
    out = []
    for r in rows:
        if any(can(env.db, env.uid, right, location=r["ship_to_location"], department=r["department_code"])
               for right in BUY_READ):  # fmt: skip
            r["tone"] = rules.request_tone(r["need_by"], r["default_lead_days"], env.today, env.calendar)
            out.append(r)
    return out


def request_count(lines: list[dict[str, Any]]) -> int:
    """How many purchase requisitions the lines belong to: the one count the dashboard card, the menu badge and the
    list of requisitions to buy all show."""
    return len({line["request_no"] for line in lines})


def requisitions_to_buy(env: Env, lines: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One row per requisition for the approved lines still to source: its items, quantity (the total of each unit),
    value, earliest need-by and the buyer's next step by the route of its lines."""
    by_request: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for line in lines:
        by_request[line["request_no"]].append(line)
    router = buying_route.Router(env.db, env.today)
    out = []
    with reading_once(env.db):  # the previews read the same rules, documents and contracts for every line
        for no, group in by_request.items():
            group.sort(key=lambda g: g["line_no"])
            needs = [g["need_by"] for g in group if g["need_by"]]
            out.append({
                "request_no": no, "names": [g["name"] for g in group], "owner": ", ".join(dict.fromkeys(g["owner"] for g in group)),
                "line_count": len(group), "tone": rules.worst(*(g["tone"] for g in group)),
                "unit_totals": unit_totals((g["uom"], g["qty"]) for g in group),
                "value": sum((g["value"] or Decimal(0) for g in group), Decimal(0)),
                "need_by": min(needs, default=None), "step": step_of(env, router, group),
                "since": min((g["decided_at"] for g in group if g["decided_at"]), default=None),
            })  # fmt: skip
    return sorted(out, key=lambda r: (r["need_by"] is None, r["need_by"], r["request_no"]))


def step_of(env: Env, router: buying_route.Router, group: list[dict[str, Any]]) -> str:
    """The row's action: the requisition page's step name for the lines' buying route; a request whose lines go
    different ways shows the first step in the order RFQ, ask the Manager, order."""
    steps = {
        buy_preview.route_of(env.db, router, g, env.today, emergency=g["priority"] == "emergency")[1].step
        for g in group
    }
    return buy_preview.first_step(steps)


def open_rfqs(env: Env) -> list[dict[str, Any]]:
    """Sent quotation requests with no award yet: suppliers asked, quotes in, reply date, the first need-by and value."""
    return _rows(
        env.db,
        f"""
        select f.no, f.due_date, f.sent_at, f.min_quotes,
               (select count(*) from rfq_supplier s where s.rfq_no = f.no) as asked,
               (select count(*) from rfq_supplier s where s.rfq_no = f.no
                  and (s.responded_at is not null or s.declined)) as answered,
               (select count(distinct q.supplier_code) from quote q where q.rfq_no = f.no) as quotes,
               (select min(q.valid_until) from quote q where q.rfq_no = f.no) as first_expiry,
               (select array_agg({supplier_name("sp")} order by sp.code) from rfq_supplier s
                  join supplier sp on sp.code = s.supplier_code where s.rfq_no = f.no) as suppliers,
               (select min(l.need_by) from rfq_line l where l.rfq_no = f.no) as need_by,
               (select string_agg(l.description, ', ' order by l.line_no) from rfq_line l where l.rfq_no = f.no) as items,
               (select count(*) from rfq_line l where l.rfq_no = f.no) as line_count,
               (select coalesce(sum(rl.qty * rl.est_price), 0) from rfq_line l join request_line rl
                  on rl.request_no = l.request_no and rl.line_no = l.request_line_no where l.rfq_no = f.no) as value,
               (select string_agg(distinct l.request_no, ', ') from rfq_line l where l.rfq_no = f.no) as requests
        from rfq f
        where f.status = 'sent' and not exists (select 1 from award a where a.rfq_no = f.no and a.lapsed_at is null)
        order by f.due_date, f.no
        """,  # noqa: S608 - a fixed fragment
    )


def ready_to_award(env: Env, rfq: dict[str, Any]) -> bool:
    return rules.ready_to_award(rfq["quotes"], rfq["answered"], rfq["asked"], rfq["due_date"], env.today)


def unconfirmed_orders(env: Env) -> list[dict[str, Any]]:
    """Sent orders the supplier has not accepted, or with a change the buyer has to decide."""
    rows = _rows(
        env.db,
        f"""
        select p.no, p.total, p.sent_at, {SUPPLIER} as supplier,
               (select count(*) from po_change c where c.po_no = p.no and c.status = 'proposed') as changes
        from po p join supplier s on s.code = p.supplier_code
        where p.status = 'sent' or exists (select 1 from po_change c where c.po_no = p.no and c.status = 'proposed')
        order by p.sent_at nulls last, p.no
        """,  # noqa: S608 - a fixed fragment
    )
    for r in rows:
        days = working_days_between(r["sent_at"].date(), env.today, env.calendar) if r["sent_at"] else 0
        r["days"] = days
        r["tone"] = rules.RED if r["changes"] else rules.age_tone(days, 1, 2)
    return rows


# ---- the key figures ------------------------------------------------------------------------------------------------


def to_buy_figure(env: Env, lines: list[dict[str, Any]]) -> dict[str, str]:
    if lines:
        sub = f"first needed {day(lines[0]['need_by'], env.today)}" if lines[0]["need_by"] else "no need-by given"
    else:
        sub = "No approved requisitions waiting for sourcing"
    shown = str(request_count(lines))  # one measure per figure: the requisitions; the value is in the list behind it
    return kpi("requests-to-buy", "Open requisitions", shown, sub, rules.worst(*(r["tone"] for r in lines)), TO_BUY)


def award_figure(env: Env, rfqs: list[dict[str, Any]]) -> dict[str, str]:
    ready = [r for r in rfqs if ready_to_award(env, r)]
    tones = []
    for r in ready:
        if r["first_expiry"] and r["first_expiry"] <= env.today + timedelta(days=3):
            tones.append(rules.RED)
        elif r["due_date"] and working_days_between(r["due_date"], env.today, env.calendar) > 2:
            tones.append(rules.AMBER)
    if ready:
        sub = f"oldest reply date {day(min(r['due_date'] for r in ready if r['due_date']), env.today)}" if any(
            r["due_date"] for r in ready) else "compare and choose the supplier"  # fmt: skip
    elif rfqs:
        due = min((r["due_date"] for r in rfqs if r["due_date"]), default=None)
        sub = f"{count(len(rfqs), 'RFQ')} open" + (f" · replies due {day(due, env.today)}" if due else "")
    else:
        sub = "no RFQ is open"
    return kpi("quotes-to-award", "Quotes to evaluate", str(len(ready)), sub, rules.worst(*tones),
               f"{RFQS}?tab=compare")  # fmt: skip


def orders_figure(env: Env, orders: list[dict[str, Any]]) -> dict[str, str]:
    if orders:
        first = orders[0]
        when = "sent today" if first["days"] == 0 else f"waiting {count(first['days'], 'working day')}"
        sub = f"{first['supplier']} · " + ("asks for a change" if first["changes"] else when)
    else:
        sub = "every sent order is accepted"
    shown = str(len(orders))
    return kpi("orders-not-confirmed", "POs pending", shown, sub, rules.worst(*(r["tone"] for r in orders)),
               f"{ORDERS}?tab=answer")  # fmt: skip


# ---- the queue ------------------------------------------------------------------------------------------------------


def own_rows(env: Env, lines: list[dict[str, Any]], rfqs: list[dict[str, Any]], orders: list[dict[str, Any]],
             risky: list[dict[str, Any]]) -> list[Row]:  # fmt: skip
    out: list[Row] = []
    titles = presentation.line_titles(env.db, [o["no"] for o in orders])
    for o in orders:
        out.append(Row(
            title=titles.get(o["no"], "Purchase order"),
            record=o["no"], href=f"#/purchase-orders/{o['no']}", detail=o["supplier"],
            reason="Change asked" if o["changes"] else "Not acknowledged", tone=o["tone"], amount=o["total"],
            note="sent " + ("today" if o["days"] == 0 else f"{count(o['days'], 'working day')} ago"),
            action="Review" if o["changes"] else "Remind", icon="send", since=o["sent_at"].date() if o["sent_at"] else None,
        ))  # fmt: skip
    for r in risky:
        late = bool(r["due"] and r["due"] < env.today)
        out.append(Row(
            title=r["description"] or r["item_code"], record=r["po_no"],
            href=f"#/purchase-orders/{r['po_no']}", detail=f"{r['supplier']} · needed {day(r['need_by'], env.today)}",
            reason="Overdue" if late else "Delayed delivery", tone=rules.RED if supply.feeds_build_soon(env, r) else rules.AMBER,
            amount=r["value"], note=f"due {day(r['due'], env.today)}", action="Follow up", icon="truck-delivery", since=r["due"],
        ))  # fmt: skip
    for r in requisitions_to_buy(env, lines):
        out.append(Row(
            title=joined(r["names"], 2), record=r["request_no"], href=f"#/requisitions/{r['request_no']}",
            detail=count(r["line_count"], "line") + " approved, not sourced", reason="To source", tone=r["tone"],
            amount=r["value"], note=f"needed {day(r['need_by'], env.today)}" if r["need_by"] else "",
            action=r["step"], icon="file-text", since=r["since"].date() if r["since"] else None,
        ))  # fmt: skip
    for f in rfqs:
        ready = ready_to_award(env, f)
        past = bool(f["due_date"] and f["due_date"] < env.today)
        short = f["asked"] < (f["min_quotes"] or 0)
        first = (f["items"] or "").split(", ")[0]
        what = first + (f" and {count(f['line_count'] - 1, 'more line')}" if f["line_count"] > 1 else "")
        state = (
            "quotes in"
            if ready
            else "no quotes back"
            if past and not f["quotes"]
            else "no quotes yet"
            if not f["quotes"]
            else "waiting for quotes"
        )
        out.append(Row(
            title=f"{what}: {state}", record=f["no"], href=f"#/rfqs/{f['no']}",
            detail=" · ".join(x for x in (joined(list(f["suppliers"] or [])), f"for {f['requests']}" if f["requests"] else "") if x),
            reason=f"Short of {count(f['min_quotes'] - f['asked'], 'supplier')}" if short else f"{f['quotes']} of {f['asked']} quotes",
            tone=rules.AMBER if past and not ready else "", when=day(f["due_date"], env.today), note="replies due",
            action="Compare" if ready else "Add supplier" if short else "Remind" if past else "Open",
            icon="file-text", since=f["sent_at"].date() if f["sent_at"] else None,
        ))  # fmt: skip
    return out


# ---- recommendations and the chart -------------------------------------------------------------------------------


def recommendations(env: Env, lines: list[dict[str, Any]], rfqs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    urgent = [r for r in lines if r["tone"] == rules.RED]
    if urgent:
        out.append(rec("Urgent buying", f"{count(len(urgent), 'line')} · {inr(sum((r['value'] or Decimal(0) for r in urgent), Decimal(0)))}",
                       f"Needed within {count(rules.URGENT_WORKING_DAYS, 'working day')} or already late: "
                       f"{joined(sorted({r['request_no'] for r in urgent}))}.", "Source them now", TO_BUY))  # fmt: skip
    silent = [r for r in rfqs if r["due_date"] and r["due_date"] < env.today and r["answered"] < r["asked"]]
    if silent:
        missing = sum(r["asked"] - r["answered"] for r in silent)
        out.append(rec("Silent suppliers", f"{count(missing, 'supplier')} not answered",
                       f"Past the reply date on {joined([r['no'] for r in silent])}.", "Send reminders", RFQS))  # fmt: skip
    out += combine(env, lines)
    ending = _rows(
        env.db,
        f"select c.code, c.valid_to, {SUPPLIER} as supplier from contract c "  # noqa: S608 - a fixed fragment
        "join supplier s on s.code = c.supplier_code where c.status = 'active' and c.valid_to between :t and :e "
        "order by c.valid_to, c.code",
        t=env.today,
        e=env.today + timedelta(days=RENEWAL_DAYS),
    )
    for c in ending[:2]:
        use = contracts.usage(env.db, c["code"])
        used = f"{use.pct_used}% used · " if use.pct_used is not None else ""
        out.append(rec("Contract renewal", f"{used}ends {day(c['valid_to'], env.today)}",
                       f"{c['code']} with {c['supplier']}. Start a period RFQ before it ends.", "Start a period RFQ",
                       f"#/contracts/{c['code']}"))  # fmt: skip
    return out[:4]


def combine(env: Env, lines: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Approved lines not yet sourced that two or more requisitions ask for the same item (at one place): the buyer
    combines them into one RFQ, or one order when a contract covers the item. Requests still waiting for approval are
    not offered (SAP combines at the buying stage)."""
    by_item: dict[tuple[str, str, str], list[dict[str, Any]]] = defaultdict(list)
    for line in lines:
        if line["item_code"]:
            by_item[combine_action.item_key(line)].append(line)
    shared = [g for g in by_item.values() if len({x["request_no"] for x in g}) > 1]
    shared.sort(key=lambda g: (-len({x["request_no"] for x in g}), g[0]["item_code"]))
    out = []
    for group in shared[:2]:
        requests = sorted({x["request_no"] for x in group})
        value = sum((x["value"] or Decimal(0) for x in group), Decimal(0))
        how = combine_action.can_combine(env.db, group, env.today) if env.can("rfq.create", "po.create") else None
        card = rec(f"Combine {count(len(requests), 'requisition')}", f"{group[0]['name']} · {inr(value)}", "",
                   combine_action.LABELS.get(how or "", f"Open {requests[0]}"), f"#/requisitions/{requests[0]}")  # fmt: skip
        out.append({**card, "kind": "combine", "how": how or "",
                    "links": [{"no": no, "href": f"#/requisitions/{no}"} for no in requests],
                    "lines": [{"request_no": x["request_no"], "line_no": x["line_no"], "name": x["name"],
                               "qty": str(x["qty"]), "uom": x["uom"]} for x in sorted(group, key=lambda x: (x["request_no"], x["line_no"]))]})  # fmt: skip
    return out


def supply_chart(env: Env, lines: list[dict[str, Any]], rfqs: list[dict[str, Any]]) -> dict[str, Any]:
    weeks = rules.weeks_from(env.today, SUPPLY_WEEKS)
    first, last = weeks[0], weeks[-1] + timedelta(days=6)
    slots: dict[str, dict[str, Decimal]] = {w.isoformat(): {"ordered": Decimal(0), "rfq": Decimal(0)} for w in weeks}

    def slot(d: Any) -> str | None:
        if d is None or d > last:
            return None
        return rules.week_start(max(d, first)).isoformat()

    for line in lines:
        key = slot(line["due"])
        if key:
            slots[key]["ordered"] += line["value"] or Decimal(0)
    for f in rfqs:
        key = slot(f["need_by"])
        if key:
            slots[key]["rfq"] += f["value"] or Decimal(0)
    bars = [
        {"week": key, "label": inr(v["ordered"] + v["rfq"]), "caption": "",
         "values": {"ordered": str(v["ordered"].quantize(CENT)), "rfq": str(v["rfq"].quantize(CENT))}}
        for key, v in slots.items() if v["ordered"] or v["rfq"]
    ]  # fmt: skip
    return {
        "key": "incoming", "kind": "weeks", "title": "Incoming supply by week",
        "sub": f"by value, next {SUPPLY_WEEKS} weeks (late lines in this week)", "unit": "Rs",
        "weeks": [w.isoformat() for w in weeks],
        "series": [
            {"key": "ordered", "label": "ordered", "color": "#2F64A8"},
            {"key": "rfq", "label": "still in RFQs (by need-by)", "color": "#9DB8DD"},
        ],
        "bars": bars, "empty": "" if bars else "Nothing is due in the next 5 weeks.",
    }  # fmt: skip


def board(env: Env) -> dict[str, Any]:
    lines = lines_to_buy(env)
    rfqs = open_rfqs(env) if env.may_read("quotations") else []
    orders = unconfirmed_orders(env) if env.may_read("orders") else []
    open_lines = supply.open_lines(env) if env.can(*supply.RISK_READ) else []
    risky = supply.visible_risks(env, open_lines)
    return {
        "headline": "",  # the owner asked for no sentence above the figures: they already say it
        "action": {"label": "Open RFQs", "href": RFQS},
        "kpis": [
            to_buy_figure(env, lines),
            award_figure(env, rfqs),
            orders_figure(env, orders),
            supply.risk_figure(env, open_lines, label="Deliveries at risk", with_value=False),
        ],
        "rows": own_rows(env, lines, rfqs, orders, risky),
        "recommendations": recommendations(env, lines, rfqs),
        "charts": [supply_chart(env, open_lines, rfqs)],
    }
