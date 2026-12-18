"""Material requests: what a production order needs from the store, the stock set aside for it, the issue at production
start, and the shortfall that becomes a purchase request.

A material request is made for each imported production order (each joiner plan of a department, and each MRP plan per
location), one line per component. Lines loaded later join its open material request, or start a new one when it is
already issued or cancelled. The store check sets stock aside for the open lines (requests/reservation.py: earliest
need-by first, only free stock, never both stocked and bought for), as happens by itself whenever stock goes up. What a
line still lacks, and no live purchase request already asks for, becomes one draft purchase request per material
request, priced at the estimate (requests/estimates.py) and sent into approval. At production start the store issues
what is set aside. Cancelling a material request follows the ERP's cancel (requests/demand_changes.py): purchase
requests not yet with the buyer are cut, the buyer gets a case for what is already ordered or out for quotation, and the
stock released is set aside at once for the next lines that need it.

The store check and issues hold the same per item-location lock as every stock posting, and the store check runs one at
a time per company, so two people pressing at once cannot set aside the same stock twice.
"""

import logging
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import ROUND_FLOOR, Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.formulas import material as rules
from p2p.formulas.calendar import business_now, business_today
from p2p.formulas.money import format_qty, round_money
from p2p.formulas.replenishment import size_purchase
from p2p.formulas.words import count
from p2p.platform import audit, input_policy, numbering, settings, tenants
from p2p.platform.sod import Actor, user
from p2p.receiving import stock
from p2p.requests import (
    combining,
    demand_changes,
    demand_list,
    drafts,
    estimates,
    reservation,
    shortage_cases,
    shortfall,
    supply_cases,
    supply_dates,
)

log = logging.getLogger(__name__)
QTY = Decimal("0.0001")
ZERO = Decimal(0)
BuyLink = tuple[int, Decimal]
# The minimum lot an MRP line's top-up reaches: the part of the planned lot no production order asked for, on a line the
# item's minimum lot sized (the figure the run used). `q` is the line's material_requirement; null for every other line.
MINIMUM_LOT_SQL = (
    "(select rl.planning_result->>'minimum_lot_applied' from mrp_line rl where q.source_kind = 'mrp' "
    "and q.mrp_demand_ref is null and rl.run_id = q.mrp_run_id and rl.item_code = q.item_code)"
)


def minimum_lot(value: str | None) -> str | None:
    """The stored minimum lot as a plain quantity ('1000.0000' becomes '1000')."""
    return format_qty(value) if value else None


class MaterialError(Exception):
    """The action makes no sense (no such request, nothing set aside, already closed)."""


# ---- making material requests from the imported production orders --------------------------------


def make_requests(
    db: Session,
    actor: Actor = audit.SYSTEM,
    *,
    today: date | None = None,
    only_mrp_run: int | None = None,
    commit: bool = True,
) -> list[str]:
    """A material request for every open production order (joiner plan of a department, MRP plan at a location) whose
    lines have none yet; lines loaded later are added to its open material request, or make a new one when it is issued
    or cancelled. An MRP plan's request is numbered `<plan>/<location>` and has no product. Only an open requirement asks
    the store (`stock`, or a sales order's bought or subcontracted product); a non-stock, service or replenishment one
    recorded `raised` is met by the order raised for it and never becomes a line here.
    Returns the numbers made or added to. Commits."""
    today = today or business_today()
    rows = db.execute(
        text(
            "select r.id, r.item_code, r.unit, r.base_qty, r.need_by, r.location_code, r.source_kind, r.basis, "
            "r.department_code, r.project_code, r.mrp_run_id, p.id as order_id, "
            "case when r.source_kind = 'mrp' then r.source_doc_no || '/' || r.location_code else r.source_doc_no end "
            "as order_no, "
            "case when r.source_kind = 'mrp' then null when r.source_kind = 'joiner' "
            "then split_part(r.line_key, '/', 1) else p.product_code end "
            "as product_code, coalesce(p.need_by, r.need_by) as order_need_by, i.base_uom "
            "from material_requirement r left join production_order p on p.id = r.production_order_id "
            "join item i on i.code = r.item_code "
            # an open requirement asks the store; a sales order's bought or subcontracted product is netted the same way
            "where r.status = 'open' and coalesce(p.status, 'open') = 'open' "
            "and r.requirement_kind in ('stock', 'non_stock', 'subcontract') "
            "and (cast(:run as bigint) is null or r.mrp_run_id = :run) "
            "and not exists (select 1 from material_request_line l where l.requirement_id = r.id) "
            "order by coalesce(p.need_by, r.need_by), order_no, r.id"
        ),
        {"run": only_mrp_run},
    ).mappings()
    by_order: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for r in rows:
        by_order.setdefault((r["source_kind"], r["order_no"]), []).append(dict(r))
    touched: list[str] = []
    for (kind, order_no), lines in by_order.items():
        head = lines[0]
        existing = db.execute(
            text(
                "select no, status from material_request where source_kind = :k and order_no = :o "
                "order by created_at desc"
            ),
            {"k": kind, "o": order_no},
        ).first()
        if existing is not None and existing.status != "open":
            existing = None  # issued or cancelled: the new lines get a request of their own
        if existing is None:
            no = numbering.next_number(db, "material_request", today, location_code=head["location_code"])
            db.execute(
                text(
                    "insert into material_request (no, production_order_id, order_no, product_code, location_code, "
                    "need_by, created_by, source_kind, department_code) "
                    "values (:no, :o, :ord, :prod, :loc, :need, :by, :kind, :dep)"
                ),
                {
                    "no": no,
                    "o": head["order_id"],
                    "ord": order_no,
                    "prod": head["product_code"],
                    "loc": head["location_code"],
                    "need": head["order_need_by"],
                    "by": actor.identity if head["mrp_run_id"] is not None else audit.SYSTEM.identity,
                    "kind": kind,
                    "dep": head["department_code"],
                },
            )
        else:
            no = existing.no
        last = db.execute(
            text("select coalesce(max(line_no), 0) from material_request_line where mr_no = :n"), {"n": no}
        ).scalar_one()
        for n, ln in enumerate(lines, start=int(last) + 1):
            db.execute(
                text(
                    "insert into material_request_line (mr_no, line_no, requirement_id, item_code, location_code, uom, "
                    "need_qty, need_by, project_code) values (:no, :n, :req, :item, :loc, :uom, :qty, :need, :project)"
                ),
                {
                    "no": no,
                    "n": n,
                    "req": ln["id"],
                    "item": ln["item_code"],
                    "loc": ln["location_code"],
                    "uom": ln["base_uom"],
                    "qty": ln["base_qty"],
                    "need": ln["need_by"],
                    "project": ln["project_code"],
                },
            )
        audit.record(
            db,
            actor,
            "material_request.create" if existing is None else "material_request.add_lines",
            "material_request",
            no,
            after={
                "order": head["order_no"],
                "lines": [
                    f"{ln['item_code']} {format_qty(ln['base_qty'])}" + (" net" if ln["basis"] == "net" else "")
                    for ln in lines
                ],
                **(
                    {"basis": {ln["item_code"]: "net" for ln in lines if ln["basis"] == "net"}}
                    if any(ln["basis"] == "net" for ln in lines)
                    else {}
                ),
            },
        )
        touched.append(no)
    demand_list.project_requirements(db, actor)
    if commit:
        db.commit()
    return touched


# ---- the store check -----------------------------------------------------------------------------


@dataclass
class LineView:
    id: int
    line_no: int
    item_code: str
    uom: str
    need: Decimal
    reserved: Decimal
    issued: Decimal
    requested: Decimal
    reserved_now: Decimal = Decimal(0)  # set aside by this check
    at_risk: Decimal = Decimal(0)  # what only late supply covers (rule Q17), after this check
    last_rejected: str | None = None  # the line's latest purchase request was rejected: not bought again by itself

    @property
    def short(self) -> Decimal:
        """Still lacking after what is issued and set aside (some of it may already be requested)."""
        return max(self.need - self.issued - self.reserved, Decimal(0))


@dataclass
class Checked:
    mr_no: str
    order_no: str
    lines: list[LineView] = field(default_factory=list)
    request: drafts.DraftRequest | None = None  # the purchase request made for what is short
    unpriced: list[str] = field(default_factory=list)  # items short with no price to estimate them with
    left_out: list[str] = field(default_factory=list)  # of those, the ones no request was written for
    combined: dict[str, str] = field(default_factory=dict)  # item -> the draft request whose line it joined
    joined: dict[int, Decimal] = field(default_factory=dict)  # material request line -> quantity bought on such a line
    department: str | None = None  # the request is raised for it (a joiner's department), else the planning one
    priority: str = "normal"  # what the person who raised the material request said (a manual request)
    reason: str | None = None  # why they asked, in their words


@dataclass
class CheckResult:
    as_of: date
    requests: list[Checked] = field(default_factory=list)
    cases: list[dict[str, Any]] = field(default_factory=list)  # late-supply cases opened by this check
    checks: list[dict[str, Any]] = field(default_factory=list)  # the stock check proposals this run made
    pending_checks: list[dict[str, Any]] = field(default_factory=list)  # existing proposals kept for confirmation

    @property
    def purchase_requests(self) -> list[drafts.DraftRequest]:
        return [c.request for c in self.requests if c.request is not None]


def _for(ln: dict[str, Any]) -> str:
    """What a material request line is for, in words: "MO-1 (MR-CKN-2627-00001)", or just the material request when it
    answers no order of its own (a person's manual request)."""
    return str(ln["mr_no"]) if ln["order_no"] == ln["mr_no"] else f"{ln['order_no']} ({ln['mr_no']})"


def _shortfall_request(
    db: Session,
    checked: Checked,
    short: list[tuple[dict[str, Any], Decimal]],
    as_of: date,
    department: str | None,
    requester: str | None,
    *,
    allow_unpriced: bool = False,
    safety_short: dict[int, Decimal] | None = None,
) -> list[list[BuyLink]]:
    """The draft purchase request for what a material request lacks (in memory), and per line the material request
    line it buys for and how much of it. Items with no price at all are left out and listed, unless a person asked for
    the purchase (`allow_unpriced`): then the line is written with no estimate and the approver sees that. A line is
    lifted to the supplier's minimum order, recording the excess, unless the company asks the buyer (`moq_excess_policy`);
    `safety_short` is what of each line's shortage only the safety stock causes, which its reason says (B7)."""
    info = drafts.item_info(db, [ln["item_code"] for ln, _ in short])
    # the account each material request was raised for (a person's manual request names one); else the department's
    accounts = {
        str(r[0]): (r[1], r[2])
        for r in db.execute(
            text("select no, cost_centre_code, gl_code from material_request where no = any(:n)"),
            {"n": sorted({ln["mr_no"] for ln, _ in short})},
        )
    }
    # A planned item can have several demand pegs. Size the purchase once per project and keep every source link.
    groups: dict[tuple[Any, ...], list[tuple[dict[str, Any], Decimal]]] = {}
    for ln, qty_short in short:
        key = ("mrp", ln["mrp_line_no"], ln["project_code"]) if ln["mrp_line_no"] is not None else ("line", ln["id"])
        groups.setdefault(key, []).append((ln, qty_short))
    lines: list[drafts.DraftLine] = []
    links: list[list[BuyLink]] = []
    policy = input_policy.load(db)
    round_up = drafts.rounds_up_moq(db)
    for group in groups.values():
        ln = group[0][0]
        qty_short = sum((qty for _, qty in group), Decimal(0))
        need = sum((source["need_qty"] for source, _ in group), Decimal(0))
        item = info[ln["item_code"]]
        mr_cost_centre, mr_gl = accounts.get(ln["mr_no"], (None, None))
        unit, factor = drafts.purchase_unit(item)
        sized = size_purchase(
            qty_short,
            base_per_purchase_unit=factor,
            moq=Decimal(item["moq"] or 0),
            whole=policy.whole(item["base_uom"], item["attributes"]),
            whole_purchase=policy.whole(unit),
            round_up_moq=round_up,
        )
        qty = sized.qty
        estimate = estimates.for_item(
            db, ln["item_code"], unit, qty, as_of, item["standard_price"], ln["location_code"]
        )
        if estimate is None:
            checked.unpriced.append(ln["item_code"])
            if not allow_unpriced:
                checked.left_out.append(
                    ln["item_code"]
                )  # a buyer is told (`_after_check`), it is never dropped silently
                continue
        price = estimate.price if estimate else None
        lines.append(
            drafts.DraftLine(
                item_code=ln["item_code"],
                item_name=item["name"],
                qty=qty,
                uom=unit,
                base_qty=qty * factor,
                est_price=price,
                value=round_money(qty * price) if price is not None else Decimal(0),
                need_by=ln["need_by"],
                gl_code=mr_gl or (str(item["gl"]) if item["gl"] is not None else None),
                reason=_short_reason(
                    ln, need, qty_short, sum(((safety_short or {}).get(src["id"], ZERO) for src, _ in group), ZERO)
                )
                + (f"; {drafts.minimum_note(sized.moq_qty, qty, unit)}" if sized.moq_qty > qty else ""),
                excess=sized.excess,
                excess_reason=sized.reason,
                category_code=item["category_code"],
                project_code=ln.get("project_code"),
                est_source=estimate.source if estimate else None,
                cost_centre_code=mr_cost_centre
                or drafts.cost_centre(db, department or ln["department_code"], ln["location_code"]),
            )
        )
        links.append([(source["id"], qty) for source, qty in group])
    if lines:
        categories = {line.category_code for line in lines}
        checked.request = drafts.DraftRequest(
            location_code=short[0][0]["location_code"],
            category_code=categories.pop() if len(categories) == 1 else None,
            priority=checked.priority,
            lines=lines,
            department=department,
            owner_code=drafts.department_head(db, department),
            requester=requester,
        )
        drafts.route(db, checked.request, as_of)
    return links


def _short_reason(ln: dict[str, Any], need: Decimal, short: Decimal, by_safety: Decimal) -> str:
    """Why a line is bought, in words; a shortage that only the safety stock causes says so (B7): the store check keeps
    the safety stock on the shelf, so stock there below it does not cover the need."""
    words = f"Short for {_for(ln)}: needs {format_qty(need)} {ln['uom']}, {format_qty(need - short)} covered"
    held = min(by_safety, short)
    if held <= 0:
        return words
    if held >= short:
        return f"{words}; short only because {format_qty(held)} {ln['uom']} is kept as safety stock"
    return f"{words}; {format_qty(held)} {ln['uom']} of it because of the safety stock"


def _safety_short(db: Session, short: dict[str, list[tuple[dict[str, Any], Decimal]]]) -> dict[int, Decimal]:
    """Per short line, what of its shortage stock held back only as safety stock would cover, shared earliest need-by
    first among the lines of each place (after this check set stock aside)."""
    lines = sorted((ln for group in short.values() for ln in group), key=lambda x: (x[0]["need_by"], x[0]["id"]))
    places = sorted({(ln["item_code"], ln["location_code"]) for ln, _ in lines})
    if not places:
        return {}
    safety = reservation.safety_stock(db, places)
    held = {p: rules.safety_held(f, safety.get(p)) for p, f in reservation.free_by_place(db, places).items()}
    out: dict[int, Decimal] = {}
    for ln, lacking in lines:
        place = (ln["item_code"], ln["location_code"])
        take = min(lacking, held.get(place, ZERO))
        if take > 0:
            out[ln["id"]] = take
            held[place] -= take
    return out


def _combine(
    db: Session, actor: Actor, checked: Checked, links: list[list[BuyLink]], window: int, as_of: date
) -> list[list[BuyLink]]:
    """Lines of the new request that an open draft line can take (same item and place, needed within the window) join
    it; the rest stay on the new request, which goes when nothing is left on it. Returns the links of the lines kept."""
    req = checked.request
    if req is None:
        return links
    kept: list[tuple[drafts.DraftLine, list[BuyLink]]] = []
    for line, sources in zip(req.lines, links, strict=True):
        target = combining.open_line(
            db, line.item_code, req.location_code, line.need_by, window, req.department, project_code=line.project_code
        )
        if target is None:
            kept.append((line, sources))
            continue
        for link in sources:
            note = f"{checked.order_no} ({checked.mr_no}) short {format_qty(link[1])}"
            combining.join(db, actor, target, need_by=line.need_by, note=note, link=link)
        checked.combined[line.item_code] = target["request_no"]
        checked.joined.update(sources)
    if len(kept) != len(req.lines):
        req.lines = [line for line, _ in kept]
        if req.lines:
            categories = {line.category_code for line in req.lines}
            req.category_code = categories.pop() if len(categories) == 1 else None
            drafts.route(db, req, as_of)
        else:
            checked.request = None
    return [sources for _, sources in kept]


def _reserve_and_buy(
    db: Session,
    actor: Actor = audit.SYSTEM,
    *,
    tenant: str | None = None,
    location: str | None = None,
    today: date | None = None,
    submit: bool = True,
    places: list[reservation.Place] | None = None,
    automatic: bool = False,
    only_mr: str | None = None,
    caps: dict[int, Decimal] | None = None,
    demand_mrs: set[str] | None = None,
    line_ids: set[int] | None = None,
    pending_cuts: list[reservation.Cut] | None = None,
    submitting_requester: str | None = None,
    allow_unpriced: bool = False,
) -> CheckResult:
    """Set stock aside and buy shortfalls when a storekeeper confirms a check or Autopilot admits demand.

    A caller passing `pending_cuts` owns the commit and the follow-up for those cuts.
    """
    as_of = today or business_today()
    db.execute(text("select pg_advisory_xact_lock(hashtext('store_check'))"))  # one check at a time per company
    wanted = set(places) if places is not None else None
    rows = [
        r
        for r in reservation.open_lines(
            db, location=location, items=sorted({i for i, _ in wanted}) if wanted else None, today=as_of
        )
        if (wanted is None or (r["item_code"], r["location_code"]) in wanted)
        and (only_mr is None or r["mr_no"] == only_mr)
        and (demand_mrs is None or r["mr_no"] in demand_mrs)
        and (line_ids is None or r["id"] in line_ids)
    ]
    result = CheckResult(as_of)
    if not rows:
        if pending_cuts is None:
            db.commit()
        return result
    taken, cuts = reservation.reserve(db, actor, rows, reservation.lock(db, rows), today=as_of, caps=caps)
    rejected = supply_dates.last_rejected(db, [r["id"] for r in rows])
    dated = supply_dates.cover_by_date(db, [r for r in rows if r.get("basis") != "net"], as_of)
    heads = {
        str(r[0]): (str(r[1]), r[2])
        for r in db.execute(
            text("select no, priority, reason from material_request where no = any(:n)"),
            {"n": sorted({str(r["mr_no"]) for r in rows})},
        )
    }
    by_request: dict[str, Checked] = {}
    short: dict[str, list[tuple[dict[str, Any], Decimal]]] = {}
    for r in rows:
        priority, reason = heads.get(str(r["mr_no"]), ("normal", None))
        checked = by_request.setdefault(
            r["mr_no"],
            Checked(r["mr_no"], r["order_no"], department=r["department_code"], priority=priority, reason=reason),
        )
        checked.lines.append(
            LineView(
                r["id"], r["line_no"], r["item_code"], r["uom"], r["need_qty"], r["reserved_qty"], r["issued_qty"],
                r["requested_qty"], taken[r["id"]], last_rejected=rejected.get(r["id"]),
            )
        )  # fmt: skip
        cover = dated.get(r["id"])
        # Late pegged supply needs a buyer case, not a second purchase request.
        coming = cover.timely + cover.late if cover is not None else r["requested_qty"]
        lacking = rules.still_short(r["need_qty"], r["issued_qty"], r["reserved_qty"], coming)
        if lacking and not (automatic and r["id"] in rejected):
            short.setdefault(r["mr_no"], []).append((r, lacking))
    safety_short = _safety_short(db, short)
    department = drafts.planning_department(db)
    window = combining.window_days(db, as_of)
    safety = reservation.safety_stock(db, sorted({(r["item_code"], r["location_code"]) for r in rows}))
    written: dict[str, drafts.DraftRequest] = {}
    grown: set[str] = set()  # requests written in this check that later lines were combined into
    for mr_no, checked in by_request.items():
        dept = checked.department or department
        links = (
            _shortfall_request(
                db,
                checked,
                short[mr_no],
                as_of,
                dept,
                submitting_requester,
                allow_unpriced=allow_unpriced,
                safety_short=safety_short,
            )  # fmt: skip
            if mr_no in short
            else []
        )
        # A personal submission covers only this person's shortfall and keeps them out of its approval chain.
        # an urgent or emergency need never waits to be combined into a draft that is not
        if not submitting_requester and checked.priority == "normal":
            links = _combine(db, actor, checked, links, window, as_of)
        grown |= set(checked.combined.values()) & set(written)
        if checked.request is not None:
            no = drafts.write(
                db,
                actor,
                checked.request,
                as_of=as_of,
                source_ref=mr_no,
                justification=(
                    f"Short for {mr_no if checked.order_no == mr_no else checked.order_no}: "
                    f"{count(len(checked.request.lines), 'item')} not in stock"
                    + (f" — {checked.reason}" if checked.reason else "")
                ),
                audit_extra={"material_request": mr_no},
            )
            db.execute(
                text(
                    "insert into material_request_buy (mr_line_id, request_no, request_line_no, qty) "
                    "values (:l, :r, :n, :q)"
                ),
                [
                    {"l": line_id, "r": no, "n": n, "q": qty}
                    for n, sources in enumerate(links, start=1)
                    for line_id, qty in sources
                ],
            )
            for n, bought in enumerate(checked.request.lines, start=1):
                combining.record_excess(db, no, n, bought.excess, bought.excess_reason)
            written[no] = checked.request
        added = {line_id: qty for sources in links for line_id, qty in sources} | checked.joined
        for line in checked.lines:
            line.requested += added.get(line.id, Decimal(0))
            if line.reserved_now or line.id in added:
                demand_list.record_material_cover(db, actor, line.id)
        changed = checked.request or checked.combined or any(ln.reserved_now for ln in checked.lines)
        if automatic and not changed:  # a run of the job that found nothing new writes nothing for this request
            result.requests.append(checked)
            continue
        audit.record(
            db,
            actor,
            "material_request.check",
            "material_request",
            mr_no,
            after={
                "reserved_now": {ln.item_code: str(ln.reserved_now) for ln in checked.lines if ln.reserved_now},
                "short": {ln.item_code: str(ln.short) for ln in checked.lines if ln.short},
                "purchase_request": checked.request.no if checked.request else None,
                "combined_into": checked.combined,
                "unpriced": checked.unpriced,
                "not_bought_rejected": {
                    ln.item_code: ln.last_rejected for ln in checked.lines if automatic and ln.last_rejected
                },
                "safety_stock": {
                    f"{i}@{loc}": str(q)
                    for (i, loc), q in safety.items()
                    if i in {ln.item_code for ln in checked.lines}
                },
            },
        )
        result.requests.append(checked)
    for no in grown:
        drafts.refresh(db, written[no], as_of)
    if pending_cuts is not None:
        pending_cuts.extend(cuts)
        return result
    db.commit()
    reservation.settle(db, tenant, cuts)
    if submit and tenant:
        drafts.submit(db, tenant, result.purchase_requests, actor, as_of)
    if tenant:
        _after_check(db, tenant, result, places, as_of)
    return result


def _live_request(db: Session, line_ids: list[int]) -> str | None:
    """The purchase request already buying for these material request lines, if one is alive (the shortages list reads
    the same: a cancelled or rejected request stops counting)."""
    found = db.execute(
        text(
            "select b.request_no from material_request_buy b "
            "join request_line rl on rl.request_no = b.request_no and rl.line_no = b.request_line_no "
            "join request r on r.no = b.request_no "
            "where b.mr_line_id = any(:ids) and b.qty > 0 and rl.status <> 'cancelled' "
            "and r.status not in ('cancelled', 'rejected') order by b.id limit 1"
        ),
        {"ids": line_ids},
    ).scalar()
    return str(found) if found else None


def _unpriced_done(db: Session, mr_no: str, item_code: str, request_no: str) -> None:
    """A request now buys for the shortage, so the buyer's task about its missing price is done."""
    if shortage_cases.close(
        db, shortage_cases.UNPRICED, {"mr_no": mr_no, "item_code": item_code}, f"{request_no} raised"
    ):
        db.commit()


def buy_shortfall(
    db: Session, actor: Actor, tenant: str, mr_no: str, item_code: str, *, requester: str | None
) -> dict[str, Any]:
    """A person's click on a confirmed shortage: the purchase request for what is still short of one item on one
    material request, sent into approval. A live purchase request already buying for it is returned instead, so a second
    click makes nothing. Nothing more is set aside from stock (the check decided that). An item with no price at all is
    written with no estimate; the approver is told and decides it."""
    line_ids = [
        int(r)
        for r in db.execute(
            text(
                "select id from material_request_line where mr_no = :m and item_code = :i and status = 'open' "
                "order by line_no"
            ),
            {"m": mr_no, "i": item_code},
        ).scalars()
    ]
    if not line_ids:
        raise MaterialError(f"{mr_no} has no open line for {item_code}")
    if no := _live_request(db, line_ids):
        _unpriced_done(db, mr_no, item_code, no)
        return {"request_no": no, "created": False, "unpriced": False}
    result = _reserve_and_buy(
        db, actor, tenant=tenant, submit=True, only_mr=mr_no, line_ids=set(line_ids),
        caps={i: Decimal(0) for i in line_ids}, submitting_requester=requester, allow_unpriced=True,
    )  # fmt: skip
    checked = next((c for c in result.requests if c.mr_no == mr_no), None)
    made = checked.request.no if checked and checked.request else None
    request_no = made or _live_request(db, line_ids)
    if request_no:
        _unpriced_done(db, mr_no, item_code, request_no)
    # nothing made: another click got there first, or nothing is short any more (or the need is still under review)
    return {
        "request_no": request_no,
        "created": made is not None,
        "unpriced": bool(checked and checked.unpriced),
    }


def store_check(
    db: Session,
    actor: Actor = audit.SYSTEM,
    *,
    tenant: str | None = None,
    location: str | None = None,
    today: date | None = None,
    submit: bool | None = None,  # None: the company setting decides when the check is confirmed
    places: list[reservation.Place] | None = None,
    automatic: bool = False,
    trigger: str | None = None,
    only_mr: str | None = None,
    mr_nos: list[str] | None = None,
    skip_pending: bool = False,
    now: datetime | None = None,
) -> CheckResult:
    """Propose a stock check for the open lines: what the stock can cover, what is held in quarantine or blocked, what
    comes in time and what comes late, what would be set aside and what would still be short. **Nothing is reserved and
    no purchase request is raised** until a storekeeper confirms it (requests/stock_check.py), as the owner requires.
    With `only_mr`, only that material request's lines are proposed (a person's own request, just raised). Then the
    late-supply cases are worked out, and the planning capability is asked for an explanation."""
    from p2p.requests import stock_check  # noqa: PLC0415 - it calls back into this module when a check is confirmed

    as_of = today or business_today()
    if tenant and automatic:
        demand_list.process_planning(db, tenant, now=now or business_now(), places=places, location=location)
    result = stock_check.propose(
        db,
        actor,
        tenant=tenant,
        places=places,
        location=location,
        today=as_of,
        trigger=trigger or ("change" if places else ("job" if automatic else "manual")),
        submit=submit,
        only_mr=only_mr,
        mr_nos=mr_nos,
        skip_pending=skip_pending,
    )
    if tenant:
        _after_check(db, tenant, result, None if only_mr else places, as_of)
        stock_check.confirm_by_autopilot(db, tenant, [str(c["no"]) for c in result.checks], now=now)
    return result


def _after_check(
    db: Session, tenant: str, result: CheckResult, places: list[reservation.Place] | None, as_of: date
) -> None:
    """What is at risk now, the late-supply cases, and the explanations to write (when that capability is on)."""
    found = supply_cases.evaluate(db, tenant, places, today=as_of)
    result.cases = found.opened
    for checked in result.requests:
        if checked.left_out:
            shortage_cases.unpriced_shortage(db, tenant, checked.mr_no, checked.left_out)
        if checked.request is not None and checked.request.priority == "emergency" and checked.request.no:
            shortage_cases.emergency_request(db, tenant, checked.request.no, reason=checked.reason)
        for ln in checked.lines:
            c = found.covers.get(ln.id)
            ln.at_risk = c.at_risk if c else Decimal(0)
    from p2p.agents import planning  # noqa: PLC0415 - the agent reads this module's results

    planning.queue_changed(db, tenant, [c.mr_no for c in result.requests])


AUTO_SUBMIT_STOCK_CHECK_REQUESTS = "auto_submit_stock_check_requests"


def submit_setting(db: Session) -> bool:
    """Whether an automatic check (job or event) sends what it makes into approval: off unless the company says so."""
    return settings.value(db, "store_check_submit", "false") == "true"


def check_after(db: Session, tenant: str | None, places: list[reservation.Place], *, why: str) -> CheckResult | None:
    """After an event that drops or moves cover (an order closed, cancelled, revised or acknowledged; a request
    rejected, cancelled or withdrawn; the buffer changed): the store check for those item-locations, by the system. Runs
    after the caller's commit; a failure is logged and left to the daily job."""
    if not tenant or not places:
        return None
    try:
        return store_check(db, audit.SYSTEM, tenant=tenant, places=sorted(set(places)), automatic=True)
    except Exception:  # noqa: BLE001 - the event already happened; the job checks again tomorrow
        db.rollback()
        log.warning("store check after %s failed for %s", why, tenant, exc_info=True)
        return None


def after_event(
    db: Session, tenant: str | None, *, po_no: str | None = None, request_no: str | None = None, why: str
) -> CheckResult | None:
    """An order or a purchase request changed in a way that drops or moves cover: check the item-locations of the
    material request lines pegged to it again (`check_after`)."""
    tenant = tenant or tenants.slug_of(str(db.get_bind().engine.url.database or ""))
    try:
        places = places_of(db, po_no=po_no, request_no=request_no)
    except Exception:  # noqa: BLE001 - the event already happened; the job checks again tomorrow
        db.rollback()
        log.warning("could not read what %s touches", po_no or request_no, exc_info=True)
        return None
    return check_after(db, tenant, places, why=why)


def all_places(db: Session) -> list[reservation.Place]:
    """Every item-location with an open material request line."""
    rows = db.execute(
        text("select distinct item_code, location_code from material_request_line where status = 'open'")
    ).all()
    return sorted((str(r[0]), str(r[1])) for r in rows)


def places_of(db: Session, *, po_no: str | None = None, request_no: str | None = None) -> list[reservation.Place]:
    """The item-locations of the open material request lines pegged to an order or a purchase request."""
    rows = db.execute(
        text(
            "select distinct m.item_code, m.location_code from material_request_buy b "
            "join material_request_line m on m.id = b.mr_line_id "
            "where m.status = 'open' and ((cast(:r as text) is not null and b.request_no = :r) or "
            "(cast(:p as text) is not null and (b.request_no, b.request_line_no) in "
            "(select request_no, request_line_no from po_line_source where po_no = :p)))"  # a cancelled order too
        ),
        {"r": request_no, "p": po_no},
    ).all()
    return sorted((str(r[0]), str(r[1])) for r in rows)


# ---- issue at production start, and cancelling ---------------------------------------------------


def _head(db: Session, mr_no: str) -> dict[str, Any]:
    row = (
        db.execute(
            text("select no, status, order_no, production_order_id from material_request where no = :n for update"),
            {"n": mr_no},
        )
        .mappings()
        .first()
    )
    if row is None:
        db.rollback()
        raise MaterialError(f"there is no material request {mr_no}")
    if row["status"] != "open":
        db.rollback()
        raise MaterialError(f"material request {mr_no} is {row['status']}")
    return dict(row)


def _open_lines(db: Session, mr_no: str) -> list[dict[str, Any]]:
    rows = db.execute(
        text(
            "select l.id, l.line_no, l.item_code, l.location_code, l.need_qty, l.reserved_qty, l.issued_qty, "
            "l.requirement_id, l.uom, i.base_uom, i.attributes from material_request_line l "
            "left join item i on i.code = l.item_code where l.mr_no = :n and l.status = 'open' "
            "order by l.line_no for update of l"
        ),
        {"n": mr_no},
    ).mappings()
    return [dict(r) for r in rows]


def _issue_line(db: Session, actor: Actor, mr_no: str, ln: dict[str, Any], qty: Decimal, today: date) -> None:
    """One line: its reservation goes down by what is issued, the stock leaves the shelf. The caller commits."""
    if qty <= 0:
        raise MaterialError(f"line {ln['line_no']}: the quantity must be more than zero")
    if qty > ln["reserved_qty"]:
        raise MaterialError(
            f"line {ln['line_no']} ({ln['item_code']}): only {format_qty(ln['reserved_qty'])} is set aside, "
            f"so {format_qty(qty)} cannot be issued; run the store check when more stock is in"
        )
    done = ln["issued_qty"] + qty == ln["need_qty"]
    db.execute(
        text(
            "update material_request_line set reserved_qty = reserved_qty - :q, issued_qty = issued_qty + :q, "
            "status = :s where id = :i"
        ),
        {"q": qty, "s": "issued" if done else "open", "i": ln["id"]},
    )
    if done:
        db.execute(text("update material_requirement set status = 'issued' where id = :r"), {"r": ln["requirement_id"]})
    demand_list.record_material_cover(db, actor, ln["id"])
    stock.issue_movement(
        db, actor, ln["item_code"], ln["location_code"], qty, reference=mr_no, today=today, keep_safety=False
    )


def issue(
    db: Session,
    user_id: int,
    mr_no: str,
    quantities: dict[int, Decimal] | None = None,
    *,
    today: date | None = None,
) -> dict[str, Decimal]:
    """At production start: issue what is set aside for the request (all of it, or the given quantity per line number,
    each no more than is set aside). The reservation goes with the stock. All or nothing. Returns item -> issued."""
    today = today or business_today()
    _head(db, mr_no)
    lines = _open_lines(db, mr_no)
    unknown = sorted(set(quantities or {}) - {ln["line_no"] for ln in lines})
    if unknown:
        db.rollback()
        raise MaterialError(f"{mr_no} has no open line {', '.join(map(str, unknown))}")
    actor = user(user_id)
    issued: dict[str, Decimal] = {}
    policy = input_policy.load(db)
    try:
        for ln in lines:
            if quantities is not None and ln["line_no"] not in quantities:
                continue
            qty = Decimal(quantities[ln["line_no"]] if quantities is not None else ln["reserved_qty"])
            if quantities is None and qty == 0:
                continue  # nothing set aside for this line yet
            attrs = ln["attributes"] if ln["uom"] == ln["base_uom"] else None
            if quantities is None and policy.whole(ln["uom"], attrs):
                qty = qty.to_integral_value(rounding=ROUND_FLOOR)
                if not qty:
                    continue
            policy.quantity(qty, ln["uom"], f"Line {ln['line_no']} quantity to issue", attributes=attrs)
            _issue_line(db, actor, mr_no, ln, qty, today)
            issued[ln["item_code"]] = qty
        if not issued:
            raise MaterialError(f"nothing is set aside for {mr_no} yet; run the store check first")
    except (MaterialError, stock.StockError, ValueError):
        db.rollback()
        raise
    left = db.execute(
        text("select count(*) from material_request_line where mr_no = :n and status = 'open'"), {"n": mr_no}
    ).scalar_one()
    if left == 0:
        db.execute(text("update material_request set status = 'issued' where no = :n"), {"n": mr_no})
    audit.record(
        db,
        actor,
        "material_request.issue",
        "material_request",
        mr_no,
        after={"issued": {k: str(v) for k, v in issued.items()}, "status": "issued" if left == 0 else "open"},
    )
    db.commit()
    return issued


def cancel(db: Session, user_id: int, mr_no: str, reason: str, *, tenant: str | None = None) -> dict[str, Any]:
    """The order is called off here rather than in the ERP: the same rules as the ERP's cancel (rule Q21). Its lines
    release their stock, purchase requests not yet with the buyer are cut (one left with nothing is cancelled), the buyer
    gets a case for what is already ordered or out for quotation, and the store one for what was already issued. The
    stock released is set aside at once for the open lines that need it. Returns what it did."""
    why = (reason or "").strip()
    if not why:
        raise MaterialError("say why the material request is cancelled")
    head = _head(db, mr_no)
    actor = user(user_id)
    tenant = tenant or tenants.slug_of(str(db.get_bind().engine.url.database or ""))
    reqs = [
        dict(r)
        for r in db.execute(
            text(
                "select q.* from material_requirement q join material_request_line l on l.requirement_id = q.id "
                "where l.mr_no = :n and l.status <> 'cancelled' order by l.line_no"
            ),
            {"n": mr_no},
        ).mappings()
    ]
    import_id = db.execute(
        text(
            "insert into demand_import (source, files, loaded, already_loaded, rejected, changed, imported_by) "
            "values (:s, '{}', 0, 0, 0, 1, :by) returning id"
        ),
        {"s": f"{mr_no} cancelled on Material requests", "by": actor.identity},
    ).scalar_one()
    applier = demand_changes.Applier(db, tenant, actor, import_id)
    change = demand_changes.Change(
        kind="manual", doc_no=head["order_no"], line_key=None, item_code=None, location_code=None, what=["cancelled"],
        before={"status": "open"}, after={"status": "cancelled", "reason": why}, label=mr_no,
        pairs=[(r, {**r, "status": "cancelled"}) for r in reqs],
    )  # fmt: skip
    applier.apply(change)
    db.execute(
        text("update material_request set status = 'cancelled', cancel_reason = :why where no = :n"),
        {"why": why, "n": mr_no},
    )
    db.execute(
        text("update production_order set status = 'cancelled' where id = :o"), {"o": head["production_order_id"]}
    )
    db.commit()
    applier.finish()
    left = sorted({ln["request_no"] for c in change.cases for ln in c.get("lines", []) if ln.get("request_no")})
    audit.record(
        db, actor, "material_request.cancel", "material_request", mr_no, before={"status": "open"},
        after={
            "status": "cancelled", "released": {k: format_qty(v) for k, v in change.released.items()},
            "purchase_requests_reduced": sorted({c["request_no"] for c in change.requests_cut}),
            "purchase_requests_cancelled": change.requests_cancelled, "purchase_requests_left": left,
            "cases": [c["task_id"] for c in change.cases],
        },
        reason=why,
    )  # fmt: skip
    db.commit()
    reservation.stock_rose(db, tenant, sorted(applier.released), why=f"{head['order_no']} ({mr_no}) was cancelled")
    return {
        "requests_cut": change.requests_cut, "requests_cancelled": change.requests_cancelled, "cases": change.cases,
        "purchase_requests_left": left,
    }  # fmt: skip


# ---- for the screen -------------------------------------------------------------------------------


def listing(db: Session, *, status: str | None = None, no: str | None = None) -> list[dict[str, Any]]:
    """Material requests, earliest need-by first, each with its lines and the purchase requests buying for them."""
    heads = [
        dict(h)
        for h in db.execute(
            text(
                "select m.no, m.order_no, m.product_code, m.location_code, loc.name as location_name, "
                "loc.city as location_city, m.need_by, m.status, m.created_at, "
                "m.cancel_reason, m.source_kind, coalesce(dec.after->>'status', sc.status) as store_check_status, "
                "sc.no as store_check_no, "
                "i.name as product_name, i.base_uom as product_uom, p.qty::text as product_qty, "
                "d.name as department_name, u.name as requester_name, "
                "coalesce(dec.at, sc.confirmed_at, sc.created_at) as store_check_at from material_request m "
                "left join item i on i.code = m.product_code "
                "left join location loc on loc.code = m.location_code "
                "left join production_order p on p.id = m.production_order_id "
                "left join department d on d.code = m.department_code "
                "left join org_user u on u.code = m.requested_by "
                "left join lateral (select no, status, confirmed_at, created_at from stock_check "
                "where mr_no = m.no order by id desc limit 1) sc on true "
                "left join audit_event dec on sc.status = 'superseded' and dec.entity = 'stock_check' "
                "and dec.entity_id = sc.no and dec.action in ('stock_check.send_back', 'stock_check.reject') "
                "where (cast(:s as text) is null or m.status = :s) "
                "and (cast(:no as text) is null or m.no = :no) order by m.need_by, m.no"
            ),
            {"s": status, "no": no},
        ).mappings()
    ]
    if not heads:
        return heads
    nos = [h["no"] for h in heads]
    buys: dict[int, list[tuple[str, str | None, Decimal]]] = {}
    for line_id, request_no, est_source, raised_qty in db.execute(
        text(
            "select b.mr_line_id, b.request_no, p.est_source, "
            "case when p.status <> 'cancelled' and r.status not in ('cancelled', 'rejected') then b.qty else 0 end "
            "from material_request_buy b "
            "join material_request_line l on l.id = b.mr_line_id "
            "join request_line p on p.request_no = b.request_no and p.line_no = b.request_line_no "
            "join request r on r.no = b.request_no "
            "where l.mr_no = any(:n) order by b.id"
        ),
        {"n": nos},
    ):
        buys.setdefault(line_id, []).append((request_no, est_source, raised_qty))
    by_no: dict[str, list[dict[str, Any]]] = {}
    figured = shortfall.figures(db, nos)
    policy = input_policy.load(db)
    for ln in db.execute(
        text(
            "select c.id, c.mr_no, c.line_no, c.item_code, c.location_code, i.name as item_name, c.uom, i.attributes, "  # noqa: S608 - fixed clause
            "c.need_qty, c.reserved_qty, "
            "c.issued_qty, c.requested_qty, c.need_by, c.status, q.basis, q.qty as entered_qty, "
            f"q.unit as entered_uom, {MINIMUM_LOT_SQL} as minimum_lot from material_request_cover c "
            "join item i on i.code = c.item_code join material_request_line l on l.id = c.id "
            "join material_requirement q on q.id = l.requirement_id where c.mr_no = any(:n) order by c.mr_no, c.line_no"
        ),
        {"n": nos},
    ).mappings():
        row = dict(ln)
        row["whole_quantity"] = policy.whole(row["uom"], row.pop("attributes"))
        row["minimum_lot"] = minimum_lot(row["minimum_lot"])
        row["issuable_qty"] = (
            row["reserved_qty"].to_integral_value(rounding=ROUND_FLOOR)
            if row["whole_quantity"]
            else row["reserved_qty"]
        )
        # lacking: what issue and stock do not cover; short (rule Q17, spec 4.1): what nothing covers, in time or late
        row["lacking_qty"] = max(row["need_qty"] - row["issued_qty"] - row["reserved_qty"], Decimal(0))
        found = figured.get(row["id"])
        c = found["cover"] if found else None
        row["short"] = c.short if c else Decimal(0)
        row.update(
            timely_qty=c.timely if c else Decimal(0), late_qty=c.late if c else Decimal(0),
            at_risk_qty=c.at_risk if c else Decimal(0), latest_arrival=found["latest_arrival"] if found else None,
            causes=found["causes"] if found else [], supply=found["supply"] if found else [],
            last_rejected=found["last_rejected"] if found else None,
        )  # fmt: skip
        linked = buys.get(row.pop("id"), [])
        row["requests"] = sorted({request for request, _, _ in linked})
        row["price_bases"] = sorted({basis for _, basis, qty in linked if basis and qty > 0})
        row["buy_qty"] = sum((qty for _, _, qty in linked), Decimal(0))
        by_no.setdefault(row.pop("mr_no"), []).append(row)
    changes: dict[str, list[dict[str, Any]]] = {}
    for c in db.execute(
        text("select id, mr_no, applied_at, what, before, after from demand_change where mr_no = any(:n) order by id"),
        {"n": nos},
    ).mappings():
        changes.setdefault(c["mr_no"], []).append(
            {"id": c["id"], "at": c["applied_at"].isoformat(), "what": list(c["what"]), "before": c["before"],
             "after": c["after"]}
        )  # fmt: skip
    notes = planning_notes(db, nos)
    levels = {
        (s.item_code, s.location_code): s
        for s in stock.stock_levels(db, location=heads[0]["location_code"] if no else None)
    }
    for h in heads:
        h["lines"] = by_no.get(h["no"], [])
        held: dict[tuple[str, str], Decimal] = {}
        for line in h["lines"]:
            key = line["item_code"], line["location_code"]
            if line["status"] == "open":
                held[key] = held.get(key, Decimal(0)) + line["reserved_qty"]
        for line in h["lines"]:
            key = line["item_code"], line["location_code"]
            level = levels.get(key)
            line["stock"] = (
                None
                if level is None
                else {
                    "on_hand": format_qty(level.on_hand),
                    "available": format_qty(level.available),
                    "reserved_elsewhere": format_qty(max(level.reserved - held.get(key, Decimal(0)), Decimal(0))),
                    "uom": level.uom,
                }
            )
        h["changes"] = changes.get(h["no"], [])
        h["at_risk"] = any(ln["at_risk_qty"] > 0 for ln in h["lines"])
        h["explanation"] = notes.get(h["no"])
    return heads


def planning_notes(db: Session, nos: list[str]) -> dict[str, dict[str, Any]]:
    """The latest explanation of each material request, if any."""
    rows = db.execute(
        text(
            "select distinct on (mr_no) mr_no, status, summary, lines, created_at, run_id from planning_note "
            "where mr_no = any(:n) order by mr_no, id desc"
        ),
        {"n": nos},
    ).mappings()
    return {
        r["mr_no"]: {"status": r["status"], "summary": r["summary"], "lines": r["lines"], "at": r["created_at"].isoformat(),
                     "run_id": r["run_id"]}
        for r in rows
    }  # fmt: skip
