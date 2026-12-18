"""Setting stock aside for open material request lines: the one service that does it, for the store check and on its own
whenever stock goes up (goods accepted at receipt or inspection, a count that finds more, a cancelled material request
giving its stock back).

Free stock (on hand less what is already set aside) goes to the open lines earliest need-by first, in two passes: first
to what no purchase request covers; then, with what is left, to what a purchase request covers that is not yet with the
buyer (its line still open, the request live): that request line is cut by as much, audited, and its requester told; a
request left with nothing to buy is cancelled. Cover already with the buyer (quotations asked, ordered) is left alone and
takes no stock. So for every line, set aside plus still coming on requests and orders never exceeds what it needs.

Stock that arrives on an order bought for a line stops counting as coming (`material_request_cover`), so the line can
take it here. Running again sets nothing more aside: it only ever takes free stock.

A net MRP line (the ERP already counted the stock) takes no free stock in place of buying and its requests are never cut
for stock: it is set aside only what arrived on what was bought for it.

Who owns the shelf is a company setting (`inventory_owner`). Where the platform owns it (the default) the set-aside is a
hold, as above. Where the ERP owns it (Q2: advisory and posted) the same figure is what the platform advises, and each
change of advice is handed to the ERP (`reservation_post`): one row per line, holding the figure last advised, `advised`
until the ERP's connector takes it (`mark_posted`). Nothing is mirrored and nothing is set aside in the ERP by this
module; a store check that is only a proposal hands nothing over, because its savepoint is rolled back.
"""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.approvals import workflow
from p2p.formulas import material as rules
from p2p.formulas.calendar import business_today
from p2p.formulas.money import format_qty
from p2p.platform import audit, notifications, settings
from p2p.platform.sod import Actor
from p2p.receiving import batches
from p2p.requests import combining, lifecycle, supply_dates
from p2p.requests.combining import LIVE_REQUEST

Place = tuple[str, str]  # (item, location)
ZERO = Decimal(0)

# who owns the shelf: the platform (a hold), or the ERP (advice it is told about)
OWNERS = ("platform", "erp")

_OPEN_LINES = """
    select l.id, l.mr_no, l.line_no, l.item_code, l.location_code, l.uom, ml.project_code, l.need_qty, l.reserved_qty, l.issued_qty,
           l.need_by, l.requested_qty, m.order_no, m.department_code, q.basis, q.mrp_line_no
    from material_request_cover l join material_request m on m.no = l.mr_no
    join material_request_line ml on ml.id = l.id join material_requirement q on q.id = ml.requirement_id
    where l.status = 'open' and m.status = 'open' {where}
      and not exists (
          select 1 from autopilot_demand_link dl join autopilot_demand_line d on d.id = dl.demand_id
          where dl.document_type = 'material_request' and dl.document_ref = l.mr_no
            and dl.document_line = cast(l.line_no as text) and dl.role = 'origin'
            and d.status in ('pending', 'held', 'declined', 'cancelled', 'observed', 'withdrawn')
            and (:managed or d.recommendation_id is not null)
            and (
                exists (
                    select 1 from autopilot_demand_link origin where origin.demand_id = d.id
                      and origin.document_type = 'requirement' and origin.role = 'origin'
                      and origin.document_ref = cast(ml.requirement_id as text)
                )
                or (d.source_kind in ('manual', 'plain_words') and d.first_seen_at >= m.created_at)
            )
      )
    order by l.need_by, m.created_at, m.no, l.line_no
"""

# what open request lines (not yet with the buyer) of live requests buy for each material request line
_OPEN_COVER = """
    select b.mr_line_id, sum(b.qty) from material_request_buy b
    join request_line rl on rl.request_no = b.request_no and rl.line_no = b.request_line_no
    join request r on r.no = b.request_no
    where b.mr_line_id = any(:ids) and rl.status = 'open' and r.status = any(:live) group by b.mr_line_id
"""

# what live requests bought for each net line, arrived or not
_BOUGHT = """
    select b.mr_line_id, sum(b.qty) from material_request_buy b
    join request_line rl on rl.request_no = b.request_no and rl.line_no = b.request_line_no
    join request r on r.no = b.request_no
    where b.mr_line_id = any(:ids) and rl.status <> 'cancelled' and r.status not in ('cancelled', 'rejected')
    group by b.mr_line_id
"""


@dataclass
class Cut:
    """A purchase request line made smaller because stock now covers part of what it bought for."""

    request_no: str
    line_no: int
    mr_no: str
    item_code: str
    taken: Decimal  # stock unit
    qty_before: Decimal
    qty_after: Decimal


def open_lines(
    db: Session, *, location: str | None = None, items: list[str] | None = None, today: date | None = None
) -> list[dict[str, Any]]:
    """The open lines the store may work, earliest need-by first, with their outstanding purchase cover."""
    from p2p.requests import demand_list  # noqa: PLC0415 - demand decisions use the reservation service

    clauses: list[str] = []
    params: dict[str, Any] = {"managed": demand_list.is_enabled(db, today or business_today())}
    if location:
        clauses.append("and l.location_code = :loc")
        params["loc"] = location
    if items is not None:
        clauses.append("and l.item_code = any(:items)")
        params["items"] = items
    return [dict(r) for r in db.execute(text(_OPEN_LINES.format(where=" ".join(clauses))), params).mappings()]


def lock(db: Session, rows: list[dict[str, Any]]) -> dict[Place, Decimal]:
    """Take the per item-location lock every stock posting takes (in a fixed order, so two callers never wait on each
    other) and lock the lines. Returns the free stock per place."""
    places = sorted({(r["item_code"], r["location_code"]) for r in rows})
    for item, loc in places:
        db.execute(text("select pg_advisory_xact_lock(hashtext(:k))"), {"k": f"stock:{item}:{loc}"})
    db.execute(
        text("select id from material_request_line where id = any(:ids) for update"), {"ids": [r["id"] for r in rows]}
    )
    return free_by_place(db, places)


def free_by_place(db: Session, places: list[Place]) -> dict[Place, Decimal]:
    """Free stock per item-location: usable on hand less what is set aside and the safety stock (it reads, takes no lock)."""
    items = sorted({i for i, _ in places})
    on_hand = {
        (r[0], r[1]): Decimal(r[2])
        for r in db.execute(
            text("select item_code, location_code, on_hand from stock_level where item_code = any(:i)"), {"i": items}
        )
    }
    held = {
        (r[0], r[1]): Decimal(r[2])
        for r in db.execute(
            text(
                "select item_code, location_code, sum(reserved_qty) from material_request_line "
                "where status = 'open' and item_code = any(:i) group by item_code, location_code"
            ),
            {"i": items},
        )
    }
    safety = safety_stock(db, places)
    return {p: rules.free_stock(on_hand.get(p, ZERO), held.get(p, ZERO), safety.get(p)) for p in places}


def safety_stock(db: Session, places: list[Place]) -> dict[Place, Decimal]:
    """The safety stock of each item-location (none recorded is none): free stock never reaches into it (C4)."""
    items = sorted({i for i, _ in places})
    found = {
        (r[0], r[1]): Decimal(r[2])
        for r in db.execute(
            text(
                "select item_code, location_code, safety_stock from item_location "
                "where item_code = any(:i) and safety_stock is not null"
            ),
            {"i": items},
        )
    }
    return {p: found[p] for p in places if p in found}


def _cut_cover(db: Session, actor: Actor, row: dict[str, Any], qty: Decimal, why: str | None = None) -> list[Cut]:
    """Take `qty` (stock unit) off what open request lines buy for a material request line, newest first, and work each
    request line out again. The caller commits."""
    links = db.execute(
        text(
            "select b.id, b.qty, b.request_no, b.request_line_no from material_request_buy b "
            "join request_line rl on rl.request_no = b.request_no and rl.line_no = b.request_line_no "
            "join request r on r.no = b.request_no where b.mr_line_id = :l and b.qty > 0 and rl.status = 'open' "
            "and r.status = any(:live) order by b.id desc for update of b"
        ),
        {"l": row["id"], "live": list(LIVE_REQUEST)},
    ).all()
    left, cuts = qty, []
    for link_id, link_qty, request_no, line_no in links:
        if left <= 0:
            break
        take = min(Decimal(link_qty), left)
        left -= take
        db.execute(text("update material_request_buy set qty = qty - :q where id = :i"), {"q": take, "i": link_id})
        reason = why or f"stock set aside for {row['order_no']} ({row['mr_no']}) covers {format_qty(take)} {row['uom']}"
        before, after = combining.reduce(db, actor, request_no, line_no, reason)
        cuts.append(Cut(request_no, line_no, row["mr_no"], row["item_code"], take, before, after))
    return cuts


def mode(db: Session) -> str:
    """Who owns the shelf: the platform (the default), or the ERP, whose reservations are advice the platform posts."""
    owner = settings.value(db, "inventory_owner", "platform")
    return owner if owner in OWNERS else "platform"


@dataclass
class Posting:
    """A figure the platform advised an ERP-owned company to set aside, and whether the ERP has taken it."""

    mr_line_id: int
    mr_no: str
    item_code: str
    qty: Decimal
    state: str


_ADVISE = """
    insert into reservation_post (mr_line_id, mr_no, line_no, item_code, location_code, qty, advised_by)
    values (:id, :mr, :line, :item, :loc, :qty, :by)
    on conflict (mr_line_id) do update
        set qty = excluded.qty, state = 'advised', advised_by = excluded.advised_by, advised_at = now(),
            attempts = reservation_post.attempts + 1
"""


def post_advice(db: Session, actor: Actor, line_ids: list[int]) -> list[Posting]:
    """Hand to an ERP-owned company what the platform now advises is set aside for these lines. One row per line, and
    only when the figure changed, so posting the same advice twice writes nothing and a later change is the new advice.
    A line with nothing set aside and nothing advised before needs no telling. Nothing happens while the platform owns the
    shelf. The caller commits."""
    if not line_ids or mode(db) != "erp":
        return []
    ids = sorted(set(line_ids))
    told = {
        int(r[0]): Decimal(r[1])
        for r in db.execute(
            text("select mr_line_id, qty from reservation_post where mr_line_id = any(:ids)"), {"ids": ids}
        )
    }
    rows = db.execute(
        text(
            "select id, mr_no, line_no, item_code, location_code, reserved_qty from material_request_line "
            "where id = any(:ids) order by id"
        ),
        {"ids": ids},
    ).mappings()
    posted: list[Posting] = []
    by_mr: dict[str, dict[str, Decimal]] = {}
    for r in rows:
        qty = Decimal(r["reserved_qty"])
        line_id = int(r["id"])
        if line_id in told and told[line_id] == qty:
            continue  # the ERP has this figure already
        if qty == 0 and line_id not in told:
            continue  # nothing set aside, nothing to tell it
        db.execute(
            text(_ADVISE),
            {
                "id": r["id"], "mr": r["mr_no"], "line": r["line_no"], "item": r["item_code"],
                "loc": r["location_code"], "qty": qty, "by": actor.identity,
            },
        )  # fmt: skip
        posted.append(Posting(int(r["id"]), str(r["mr_no"]), str(r["item_code"]), qty, "advised"))
        by_mr.setdefault(str(r["mr_no"]), {})[str(r["item_code"])] = qty
    for mr_no, items in by_mr.items():
        audit.record(
            db, actor, "reservation.post", "material_request", mr_no,
            after={"advised": {item: str(qty) for item, qty in items.items()}, "owner": "erp"},
        )  # fmt: skip
    return posted


def mark_posted(db: Session, mr_line_id: int, external_ref: str) -> bool:
    """The ERP has taken the advice for this line, under its own reference. False when the advice moved again before it
    was taken, so the line stays `advised` with the newer figure. The outbound connector (WP12) is the caller; it commits."""
    taken = db.execute(
        text(
            "update reservation_post p set state = 'posted', erp_ref = :ref, posted_at = now() "
            "from material_request_line l where l.id = p.mr_line_id and p.mr_line_id = :id "
            "and p.qty = l.reserved_qty and p.state = 'advised' returning p.mr_line_id"
        ),
        {"ref": external_ref, "id": mr_line_id},
    ).first()
    return taken is not None


def awaiting_erp(db: Session) -> list[Posting]:
    """The advice an ERP-owned company still has to be told, oldest first."""
    return [
        Posting(int(r[0]), str(r[1]), str(r[2]), Decimal(r[3]), str(r[4]))
        for r in db.execute(
            text(
                "select mr_line_id, mr_no, item_code, qty, state from reservation_post "
                "where state = 'advised' order by advised_at, mr_no, line_no"
            )
        )
    ]


def reserve(
    db: Session,
    actor: Actor,
    rows: list[dict[str, Any]],
    free: dict[Place, Decimal],
    *,
    today: date | None = None,
    caps: dict[int, Decimal] | None = None,
) -> tuple[dict[int, Decimal], list[Cut]]:
    """Set free stock aside for the lines (from `open_lines`, locked with `lock`), as the module says. The rows are
    updated in place (set aside, still coming). The caller commits, then calls `settle`. `caps` limits what one line may
    take (a storekeeper corrected the shelf downwards). Returns what each line took now, and the request lines cut."""
    ids = [r["id"] for r in rows]
    # stock comes first: an order nobody bought for is counted only for what stock leaves short (supply_dates)
    dated = supply_dates.cover_by_date(db, [r for r in rows if r.get("basis") != "net"], today, free_orders=False)
    open_cover: dict[int, Decimal] = {
        int(r[0]): Decimal(r[1]) for r in db.execute(text(_OPEN_COVER), {"ids": ids, "live": list(LIVE_REQUEST)})
    }
    net = [r["id"] for r in rows if r.get("basis") == "net"]
    bought = {int(r[0]): Decimal(r[1]) for r in db.execute(text(_BOUGHT), {"ids": net})} if net else {}
    by_place: dict[Place, list[dict[str, Any]]] = {}
    for r in rows:
        by_place.setdefault((r["item_code"], r["location_code"]), []).append(r)
    taken: dict[int, Decimal] = {}
    cuts: list[Cut] = []
    for place, lines in by_place.items():
        shelf = batches.Shelf.for_place(db, *place, today or business_today())
        wants = [
            (
                rules.net_want(
                    r["need_qty"],
                    r["issued_qty"],
                    r["reserved_qty"],
                    r["requested_qty"],
                    bought.get(r["id"], Decimal(0)),
                ),
                Decimal(0),
            )
            if r.get("basis") == "net"
            else _wants(r, dated[r["id"]], Decimal(open_cover.get(r["id"], 0)))
            for r in lines
        ]
        for r, (take, over) in zip(lines, rules.allocate(wants, free.get(place, Decimal(0))), strict=True):
            if caps is not None and r["id"] in caps:
                allowed = max(caps[r["id"]], Decimal(0))
                over = min(over, max(allowed - take, Decimal(0)))
                take = min(take, allowed)
            if shelf is not None and (take or over):
                take, over = shelf.fit(r["need_by"], take, over)
            taken[r["id"]] = take + over
            if not take + over:
                continue
            r["reserved_qty"] += take + over
            db.execute(
                text("update material_request_line set reserved_qty = :q where id = :i"),
                {"q": r["reserved_qty"], "i": r["id"]},
            )
            if over:
                cuts += _cut_cover(db, actor, r, over)
                r["requested_qty"] -= over
    from p2p.requests import demand_list  # noqa: PLC0415 - the projection reads domain allocation

    for line_id, qty in taken.items():
        if qty:
            demand_list.record_material_cover(db, actor, line_id)
    if taken:  # an ERP-owned company is told what is set aside for every line this check looked at
        post_advice(db, actor, [r["id"] for r in rows])
    return taken, cuts


def _wants(row: dict[str, Any], dated: supply_dates.LineCover, open_cover: Decimal) -> tuple[Decimal, Decimal]:
    """A line takes stock first for what nothing covers and what only late supply covers (stock now beats a late
    order); then in place of cover not yet with the buyer, for what it still lacks."""
    c = rules.cover(row["need_qty"], row["issued_qty"], row["reserved_qty"], dated.timely, dated.late)
    return c.short + c.at_risk, rules.releasable_timed(c, open_cover)


def release_latest(
    db: Session, actor: Actor, item: str, location: str, qty: Decimal, why: str
) -> dict[str, dict[str, Decimal]]:
    """Give back `qty` of what is set aside at a place, from the lines needed latest first (the earliest order keeps its
    stock). The caller holds the place's lock and commits. Returns per material request what it gave back."""
    left = qty
    given: dict[str, dict[str, Decimal]] = {}
    released: list[int] = []
    for row in db.execute(
        text(
            "select l.id, l.mr_no, l.reserved_qty from material_request_line l join material_request m on m.no = l.mr_no "
            "where l.status = 'open' and l.reserved_qty > 0 and l.item_code = :i and l.location_code = :l "
            "order by l.need_by desc, m.created_at desc, l.mr_no desc, l.line_no desc for update of l"
        ),
        {"i": item, "l": location},
    ).mappings():
        if left <= 0:
            break
        take = min(Decimal(row["reserved_qty"]), left)
        left -= take
        db.execute(
            text("update material_request_line set reserved_qty = reserved_qty - :q where id = :i"),
            {"q": take, "i": row["id"]},
        )
        released.append(int(row["id"]))
        given.setdefault(row["mr_no"], {})[item] = given.get(row["mr_no"], {}).get(item, ZERO) + take
    for mr_no, items in given.items():
        audit.record(
            db, actor, "material_request.release", "material_request", mr_no,
            after={"released": {i: str(q) for i, q in items.items()}, "location": location}, reason=why,
        )  # fmt: skip
    post_advice(db, actor, released)  # an ERP-owned company is told the smaller figure
    return given


def settle(
    db: Session, tenant: str | None, cuts: list[Cut], *, why: str = "Stock now covers what it was raised for"
) -> list[str]:
    """After the cut is committed: a request with nothing left to buy is cancelled, and each requester hears of the cut.
    Returns the requests cancelled."""
    cancelled: list[str] = []
    for no in sorted({c.request_no for c in cuts}):
        reason = f"{why}: " + "; ".join(
            f"{c.item_code} {format_qty(c.qty_before)} -> {format_qty(c.qty_after)} ({c.mr_no})"
            for c in cuts
            if c.request_no == no
        )
        if lifecycle.cancel_emptied(db, tenant, no, reason):
            cancelled.append(no)
            continue
        requester = db.execute(text("select requester from request where no = :n"), {"n": no}).scalar()
        workflow.notify_person(
            db, tenant, requester, "request", f"Request {no} was made smaller", reason, link=f"#/requisitions/{no}"
        )
    return cancelled


def _tell_store(
    db: Session, tenant: str, reserved: dict[str, dict[str, Decimal]], orders: dict[str, str], why: str
) -> None:
    """Everyone who manages material requests sees it in the app (no email: it is on their material requests page)."""
    what = "; ".join(
        f"{orders[mr]} ({mr}): " + ", ".join(f"{format_qty(q)} {item}" for item, q in items.items())
        for mr, items in reserved.items()
    )
    store = [
        int(r[0])
        for r in db.execute(
            text(
                "select distinct ur.user_id from user_role ur join role_permission rp on rp.role = ur.role "
                "where rp.action = 'material.manage' order by 1"
            )
        )
    ]
    for user_id in store:
        notifications.notify(
            db, tenant, user_id, "material", "Stock set aside for production", f"{why}: set aside {what}.",
            link="#/material-requests", email=False,
        )  # fmt: skip


def stock_rose(db: Session, tenant: str | None, places: list[Place], *, why: str) -> dict[str, dict[str, Decimal]]:
    """Stock went up at these item-locations: propose the store check again for the open lines there, for a storekeeper
    to confirm. Nothing is set aside by itself (D-4): a receipt, an inspection, a count or a release only produces a
    fresh proposal. Commits. Returns {}: no quantity is set aside here."""
    wanted = sorted(set(places))
    if not wanted:
        return {}
    from p2p.requests import material  # noqa: PLC0415 - it calls back into this module when a check is confirmed

    material.store_check(db, audit.SYSTEM, tenant=tenant, places=wanted, automatic=True)
    return {}
