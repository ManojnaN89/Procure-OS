"""The check before ordering: what is already there for each line, what is left to ask for, and whether the request repeats
another one.

Per line: stock on hand and the free supply that covers it: free stock, requests and orders for the same need, and
possible repeats (`free_supply.py`: supply for a different need is never counted). The suggested net quantity is the
quantity asked for less that free supply ('20 ordered, 10 received, 20 requested' suggests 10). A request is flagged as a possible repeat of another when they ask for the same item
at the same location with need dates close together (the company's duplicate window), or for lines worded almost the same.
Submitting a flagged request needs a reason from the person who goes ahead.
"""

import difflib
import json
import re
from dataclasses import dataclass, field
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.formulas.money import format_qty
from p2p.formulas.words import count, unit_words
from p2p.platform import audit, numbering
from p2p.platform.sod import user
from p2p.requests import free_supply

D = Decimal
QTY = D("0.0001")
TEXT_SIMILARITY = 0.82  # how alike two wordings must be to count as the same thing
LIVE_REQUEST = ("draft", "submitted", "approved", "returned")


class DuplicateError(Exception):
    def __init__(self, message: str, duplicates: list["Duplicate"] | None = None) -> None:
        super().__init__(message)
        self.duplicates = duplicates or []


@dataclass
class LineCheck:
    line_no: int
    item_code: str | None
    name: str
    qty: Decimal
    uom: str | None
    base_qty: Decimal
    on_hand: Decimal
    open_requests: Decimal  # other requests still asking for the item here (stock units)
    open_po_balance: Decimal  # ordered but not yet sent to the supplier, still to receive
    inbound: Decimal  # sent to the supplier, still to receive
    suggested_net_qty: Decimal  # in the unit of the line
    free_stock: Decimal = D(0)  # on hand and not set aside for any need, safety stock kept back
    counted: list[dict[str, str]] = field(default_factory=list)  # what was counted, each with its number and quantity

    @property
    def warning(self) -> str | None:
        """Why the line is covered or may be a repeat, naming what was counted. None when nothing free covers it."""
        covered = [c["text"] for c in self.counted if c["why"] != free_supply.REPEAT]
        repeats = [c["text"] for c in self.counted if c["why"] == free_supply.REPEAT]
        clauses = (["Already covered: " + "; ".join(covered)] if covered else []) + (
            [_capital("; ".join(repeats))] if repeats else []
        )
        return ". ".join(clauses) or None


def _capital(words: str) -> str:
    return words[:1].upper() + words[1:]


@dataclass
class Duplicate:
    other_request: str
    other_status: str
    similarity: Decimal  # the share of the lines that repeat, 0 to 1
    kind: str  # same_items or similar_text
    lines: list[dict[str, Any]] = field(default_factory=list)
    overridden: bool = False
    override_reason: str | None = None

    @property
    def likely(self) -> bool:
        return self.similarity >= D("0.99") and all(ln["same_qty"] for ln in self.lines)


# ---- the numbers for each line ----------------------------------------------------------------


def _setting(db: Session, key: str, default: str) -> str:
    for table in ("app_setting", "org_setting"):
        value = db.execute(text(f"select value from {table} where key = :k"), {"k": key}).scalar()  # noqa: S608
        if value not in (None, ""):
            return str(value)
    return default


def _lines(db: Session, request_no: str) -> list[dict[str, Any]]:
    return [
        dict(r)
        for r in db.execute(
            text(
                "select rl.line_no, rl.item_code, coalesce(i.name, rl.free_text) as name, rl.qty, rl.uom, "
                "coalesce(rl.base_qty, rl.qty) as base_qty, coalesce(rl.need_by, r.need_by) as need_by, "
                "coalesce(rl.delivery_location, r.ship_to_location) as loc, i.base_uom, rl.status from request_line rl "
                "join request r on r.no = rl.request_no left join item i on i.code = rl.item_code "
                "where rl.request_no = :n and rl.status <> 'cancelled' order by rl.line_no"
            ),
            {"n": request_no},
        ).mappings()
    ]


def line_checks(db: Session, request_no: str) -> list[LineCheck]:
    window = int(_setting(db, "duplicate_window_days", "14"))
    repeats = [
        (d.other_request, p["other_line_no"], p["line_no"]) for d in find_duplicates(db, request_no) for p in d.lines
    ]
    out: list[LineCheck] = []
    taken: dict[tuple[str, str], Decimal] = {}  # free stock earlier lines of this request already count
    for ln in _lines(db, request_no):
        qty, base_qty = D(ln["qty"]), D(ln["base_qty"])
        on_hand = free = D(0)
        supply: list[free_supply.Supply] = []
        if ln["item_code"]:
            on_hand = D(
                db.execute(
                    text(
                        "select coalesce(sum(on_hand), 0) from stock_level where item_code = :i and location_code = :l"
                    ),
                    {"i": ln["item_code"], "l": ln["loc"]},
                ).scalar_one()
            )
            mine = {(o, other_line) for o, other_line, line_no in repeats if line_no == ln["line_no"]}
            if ln["status"] in ("open", "sourcing"):  # a line ordered or received has nothing left to check
                key = (ln["item_code"], ln["loc"])
                supply = free_supply.free_supply(db, request_no, ln, mine, window, taken.get(key, D(0)))
                free = sum((s.qty for s in supply if s.kind == "stock"), D(0))
                taken[key] = taken.get(key, D(0)) + min(free, base_qty)
        open_requests = sum((s.qty for s in supply if s.kind == "request"), D(0))
        open_po = sum((s.qty for s in supply if s.kind == "order" and not s.sent), D(0))
        inbound = sum((s.qty for s in supply if s.kind == "order" and s.sent), D(0))
        coming = sum((s.qty for s in supply), D(0))
        net_base = max(base_qty - coming, D(0))
        suggested = (net_base * qty / base_qty).quantize(QTY, rounding=ROUND_HALF_UP) if base_qty > 0 else qty
        out.append(
            LineCheck(
                ln["line_no"], ln["item_code"], ln["name"], qty, ln["uom"], base_qty,
                on_hand.quantize(QTY), open_requests.quantize(QTY), open_po.quantize(QTY), inbound.quantize(QTY), suggested,
                free.quantize(QTY), [_counted(s, ln["base_uom"]) for s in supply],
            )
        )  # fmt: skip
    return out


def _counted(s: free_supply.Supply, uom: str | None) -> dict[str, str]:
    """One thing that was counted, in words with its number and quantity (the stock unit)."""
    amount = f"{format_qty(s.qty.quantize(QTY))} {unit_words(uom)}".strip()
    where = "on the way" if s.sent else "on order, not yet sent"
    if s.kind == "stock":
        words = f"{amount} free stock"
    elif s.why == free_supply.REPEAT:
        words = f"possible repeat of {s.ref} ({amount}{'' if s.kind == 'request' else ', ' + where})"
    elif s.kind == "request":
        words = f"{s.ref} ({amount}, same need)"
    else:
        words = f"{s.ref} ({amount} {where})"
    return {"kind": s.kind, "ref": s.ref, "qty": format_qty(s.qty.quantize(QTY)), "why": s.why, "text": words}


# ---- is it a repeat? --------------------------------------------------------------------------


def _words(s: str) -> str:
    return re.sub(r"[^a-z0-9 ]", " ", s.lower()).strip()


def text_similarity(a: str, b: str) -> float:
    """How alike two wordings are, 0 to 1: the better of character-level likeness and shared words."""
    x, y = _words(a), _words(b)
    if not x or not y:
        return 0.0
    chars = difflib.SequenceMatcher(None, x, y).ratio()
    tx, ty = set(x.split()), set(y.split())
    return max(chars, len(tx & ty) / len(tx | ty))


def _material_requests(source_ref: str | None, prefix: str | None) -> set[str]:
    """The material requests a purchase request buys for, from its source reference (MR-... numbers, comma-separated)."""
    if not source_ref or not prefix:
        return set()
    refs = {r.strip() for r in source_ref.split(",") if r.strip()}
    return refs if all(r.startswith(f"{prefix}-") for r in refs) else set()


OPEN_ORDER = ("draft", "submitted", "approved", "sent", "acknowledged", "part_received")


def demand_candidates(
    db: Session,
    item: str,
    location: str,
    today: date,
    window: int,
    excluded: list[str],
    need_by: date | None = None,
) -> list[dict[str, Any]]:
    """Open known-item matches by creation date, with both endpoints included, then the lines already on an open order
    whose need date is within the window of `need_by` (a request is closed once all its lines are ordered, but a
    repeat of what is on order is still a repeat). An order is listed under the request it was made for."""
    found = [
        dict(row)
        for row in db.execute(
            text("""
        select o.no as request_no, ol.line_no, o.status, ol.qty, ol.uom,
            (o.created_at at time zone 'Asia/Kolkata')::date as created_on, o.approval_round
        from request o join request_line ol on ol.request_no = o.no
        where o.status = any(:live) and ol.status in ('open', 'sourcing')
          and ol.item_code = :item and coalesce(ol.delivery_location, o.ship_to_location) = :loc
          and (o.created_at at time zone 'Asia/Kolkata')::date between :d - :w and :d
          and not (o.no = any(:excluded))
        order by o.no, ol.line_no
    """),
            {"item": item, "loc": location, "d": today, "w": window, "excluded": excluded, "live": list(LIVE_REQUEST)},
        ).mappings()
    ]
    seen = {row["request_no"] for row in found}
    ordered = db.execute(
        text("""
        select o.no as request_no, ol.line_no, o.status, ol.qty, ol.uom,
            (o.created_at at time zone 'Asia/Kolkata')::date as created_on, o.approval_round, p.no as po_no
        from po_line l join po p on p.no = l.po_no
        join request o on o.no = l.request_no join request_line ol on ol.request_no = o.no and ol.line_no = l.request_line_no
        where p.status = any(:open) and l.status in ('open', 'part_received') and ol.status = 'ordered'
          and l.item_code = :item and coalesce(ol.delivery_location, o.ship_to_location) = :loc
          and (o.created_at at time zone 'Asia/Kolkata')::date between :d - :w and :d
          and (cast(:need as date) is null or coalesce(l.need_by, ol.need_by, o.need_by) is null
               or abs(coalesce(l.need_by, ol.need_by, o.need_by) - cast(:need as date)) <= :w)
          and not (o.no = any(:excluded))
        order by o.no, ol.line_no
    """),
        {
            "item": item, "loc": location, "d": today, "w": window, "excluded": excluded, "need": need_by,
            "open": list(OPEN_ORDER),
        },
    ).mappings()  # fmt: skip
    return found + [dict(row) for row in ordered if row["request_no"] not in seen]


def find_duplicates(db: Session, request_no: str) -> list[Duplicate]:
    """The other requests this one looks like a repeat of, most alike first (it does not write anything).

    Two requests that each buy the shortfall of different material requests are not repeats: each production order needs
    its own material, and the store check already counted what was on the shelf and on order.
    """
    me = db.execute(
        text("select (created_at at time zone 'Asia/Kolkata')::date as day, source_ref from request where no = :n"),
        {"n": request_no},
    ).first()
    if me is None:
        raise DuplicateError(f"request {request_no} does not exist")
    window = int(_setting(db, "duplicate_window_days", "14"))
    mine = _lines(db, request_no)
    if not mine:
        return []
    others = db.execute(
        text(
            "select o.no, o.status, o.source_ref, ol.line_no, ol.item_code, coalesce(i.name, ol.free_text) as name, ol.qty, "
            "coalesce(ol.need_by, o.need_by) as need_by, coalesce(ol.delivery_location, o.ship_to_location) as loc "
            "from request o join request_line ol on ol.request_no = o.no left join item i on i.code = ol.item_code "
            "where o.no <> :n and o.status in ('draft', 'submitted', 'approved', 'returned') "
            "and ol.status <> 'cancelled' "
            "and abs((o.created_at at time zone 'Asia/Kolkata')::date - :d) <= :w "
            "and coalesce(ol.delivery_location, o.ship_to_location) = any(:locs) order by o.no, ol.line_no"
        ),
        {"n": request_no, "d": me[0], "w": window, "locs": sorted({ln["loc"] for ln in mine})},
    ).mappings()
    by_request: dict[str, list[dict[str, Any]]] = {}
    for r in others:
        by_request.setdefault(r["no"], []).append(dict(r))
    prefix = numbering.prefix(db, "material_request")
    mine_for = _material_requests(me[1], prefix)
    found: list[Duplicate] = []
    for no, lines in by_request.items():
        theirs_for = _material_requests(lines[0]["source_ref"], prefix)
        if mine_for and theirs_for and not mine_for & theirs_for:
            continue
        pairs: list[dict[str, Any]] = []
        used: set[int] = set()
        for ln in mine:
            for other in lines:
                if (
                    other["line_no"] in used
                    or other["loc"] != ln["loc"]
                    or not free_supply.close(ln["need_by"], other["need_by"], window)
                ):
                    continue
                if ln["item_code"]:
                    same = other["item_code"] == ln["item_code"]
                    alike = 1.0 if same else 0.0
                else:
                    same = False
                    alike = text_similarity(ln["name"] or "", other["name"] or "")
                if (ln["item_code"] and same) or (not ln["item_code"] and alike >= TEXT_SIMILARITY):
                    used.add(other["line_no"])
                    pairs.append(
                        {
                            "line_no": ln["line_no"],
                            "other_line_no": other["line_no"],
                            "name": ln["name"],
                            "same_qty": D(ln["qty"]) == D(other["qty"]),
                            "wording": round(alike, 2) if not ln["item_code"] else None,
                        }
                    )
                    break
        if not pairs:
            continue
        total = max(len(mine), len(_lines(db, no)))
        similarity = (D(len(pairs)) / D(total)).quantize(D("0.001"))
        kind = (
            "same_items"
            if any(ln["item_code"] for ln in mine if ln["line_no"] in {p["line_no"] for p in pairs})
            else "similar_text"
        )
        found.append(Duplicate(no, lines[0]["status"], similarity, kind, pairs))
    found.sort(key=lambda d: (-d.similarity, d.other_request))
    return found


# ---- flags, overrides and the gate at submission ----------------------------------------------


def record_flags(db: Session, request_no: str, dups: list[Duplicate]) -> None:
    for d in dups:
        db.execute(
            text(
                "insert into request_check (request_no, kind, other_request, similarity, detail) "
                "values (:n, 'duplicate', :o, :s, cast(:d as jsonb)) "
                "on conflict (request_no, kind, other_request) do update set similarity = :s, detail = cast(:d as jsonb)"
            ),
            {"n": request_no, "o": d.other_request, "s": d.similarity, "d": _json({"lines": d.lines, "kind": d.kind})},
        )


def _json(value: Any) -> str:
    return json.dumps(value, default=str)


def with_overrides(db: Session, request_no: str, dups: list[Duplicate]) -> list[Duplicate]:
    given = {
        r[0]: r[1]
        for r in db.execute(
            text(
                "select other_request, override_reason from request_check "
                "where request_no = :n and kind = 'duplicate' and override_reason is not null"
            ),
            {"n": request_no},
        )
    }
    for d in dups:
        if d.other_request in given:
            d.overridden, d.override_reason = True, given[d.other_request]
    return dups


def override(db: Session, request_no: str, reason: str, user_id: int) -> list[Duplicate]:
    """A person says why the request goes ahead although it looks like a repeat. The reason is kept with their name."""
    if not (reason or "").strip():
        raise DuplicateError("a reason is needed to go ahead with a request that looks like a repeat")
    dups = find_duplicates(db, request_no)
    if not dups:
        raise DuplicateError(f"{request_no} does not look like a repeat of anything")
    record_flags(db, request_no, dups)
    db.execute(
        text(
            "update request_check set override_reason = :r, overridden_by = :u, overridden_at = now() "
            "where request_no = :n and kind = 'duplicate' and other_request = any(:o)"
        ),
        {"r": reason.strip(), "u": str(user_id), "n": request_no, "o": [d.other_request for d in dups]},
    )
    audit.record(
        db, user(user_id), "request.duplicate_override", "request", request_no,
        after={"repeats": [d.other_request for d in dups]}, reason=reason.strip(),
    )  # fmt: skip
    db.commit()
    return with_overrides(db, request_no, dups)


def gate(db: Session, request_no: str, override_reason: str | None, user_id: int) -> list[Duplicate]:
    """Called before a request is submitted by a person. Returns the repeats that were gone ahead with; raises when some
    have not been given a reason."""
    dups = find_duplicates(db, request_no)
    if not dups:
        return []
    record_flags(db, request_no, dups)
    db.commit()
    dups = with_overrides(db, request_no, dups)
    if override_reason and override_reason.strip() and any(not d.overridden for d in dups):
        dups = override(db, request_no, override_reason, user_id)
    open_ = [d for d in dups if not d.overridden]
    if open_:
        names = ", ".join(
            f"{d.other_request} ({'a likely repeat' if d.likely else 'possibly a repeat'}, {count(len(d.lines), 'line')} alike)"
            for d in open_
        )
        raise DuplicateError(f"{request_no} looks like a repeat of {names}. Give a reason to go ahead.", open_)
    return dups
