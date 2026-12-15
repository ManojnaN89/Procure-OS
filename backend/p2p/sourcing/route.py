"""The buying route of a request line (D37): the rule version in force and the facts from our own records.

The thresholds are rows of `buying_route_rule`, one per version; a category row can only make the company's rule
stricter. The facts are the item's last purchase, the supplier's delivery record, the prices on file and what was
already asked for the same item in the window. The comparisons themselves are in formulas/buying_route.py.
"""

from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.formulas import buying_route as br
from p2p.formulas import scoring as scoring_rules
from p2p.formulas.contracts import ContractUse
from p2p.formulas.money import round_money
from p2p.formulas.sourcing import PriceOption, pick_contract_price
from p2p.formulas.suppliers import DocumentCheck, SupplierDocument, check_documents, required_documents
from p2p.masters import regions
from p2p.platform import audit
from p2p.platform.read_memo import remembered
from p2p.platform.sod import Actor
from p2p.sourcing import documents, order_history
from p2p.suppliers import scoring

THRESHOLDS = (
    "agree_above",
    "reorder_within_days",
    "reorder_on_time_pct",
    "reorder_below",
    "reorder_price_pct",
    "two_quotes_from",
    "three_quotes_above",
    "window_days",
)
TZ_NAME = "Asia/Kolkata"


class RouteError(Exception):
    pass


# ---- the rule ---------------------------------------------------------------------------------


@remembered
def in_force_row(db: Session, category: str | None, as_of: date) -> dict[str, Any] | None:
    """The row in force on the date: the company's (category None) or a category's own."""
    row = (
        db.execute(
            text(
                "select * from buying_route_rule where category_code is not distinct from :c and effective_from <= :d "
                "and (effective_to is null or effective_to >= :d) order by version desc limit 1"
            ),
            {"c": category, "d": as_of},
        )
        .mappings()
        .first()
    )
    return dict(row) if row else None


def rule_for(db: Session, category: str | None, as_of: date) -> br.RouteRule:
    """The company's rule in force on the date, made stricter by the category's row when it has one."""
    base = in_force_row(db, None, as_of)
    if base is None:
        raise RouteError(f"no buying route rule is in force on {as_of}")
    rule = br.RouteRule(
        version=f"buying_route v{base['version']}",
        agree_above=Decimal(base["agree_above"]),
        reorder_within_days=int(base["reorder_within_days"]),
        reorder_on_time_pct=Decimal(base["reorder_on_time_pct"]),
        reorder_below=Decimal(base["reorder_below"]),
        reorder_price_pct=Decimal(base["reorder_price_pct"]),
        two_quotes_from=Decimal(base["two_quotes_from"]),
        three_quotes_above=Decimal(base["three_quotes_above"]),
        window_days=int(base["window_days"]),
    )
    own = in_force_row(db, category, as_of) if category else None
    if own is None:
        return rule
    return br.stricter(rule, own, f"{rule.version} + {category} v{own['version']}")


def save_rule(
    db: Session,
    actor: Actor,
    values: dict[str, Any],
    *,
    category: str | None = None,
    effective_from: date,
    note: str | None = None,
    apply: bool = True,
) -> int:
    """Make the next version of the company's rule (category None) or of a category's row, from a date. The version in
    force until then ends the day before. A category row keeps only the thresholds it names. Returns the version.
    With apply False it only checks the change and says which version it would be."""
    unknown = set(values) - set(THRESHOLDS)
    if unknown:
        raise RouteError(f"not a threshold of the buying route: {', '.join(sorted(unknown))}")
    current = in_force_row(db, category, effective_from)
    if category is None:
        if current is None:
            raise RouteError("the company has no buying route rule to change")
        values = {k: values.get(k, current[k]) for k in THRESHOLDS}
    problems = br.check_rule(values)
    if problems:
        raise RouteError("; ".join(problems))
    version = int(
        db.execute(
            text(
                "select coalesce(max(version), 0) + 1 from buying_route_rule where category_code is not distinct from :c"
            ),
            {"c": category},
        ).scalar_one()
    )
    if not apply:
        return version
    if current is not None:
        db.execute(
            text("update buying_route_rule set effective_to = :t where id = :i"),
            {"t": effective_from - timedelta(days=1), "i": current["id"]},
        )
    db.execute(
        text(
            f"insert into buying_route_rule (category_code, version, effective_from, note, created_by, {', '.join(values)}) "  # noqa: S608 - column names are checked against THRESHOLDS
            f"values (:c, :v, :f, :n, :by, {', '.join(':' + k for k in values)})"
        ),
        {"c": category, "v": version, "f": effective_from, "n": note, "by": f"{actor.kind}:{actor.id}", **values},
    )
    label = f"{category or 'company'} v{version}"
    audit.record(
        db,
        actor,
        "buying_route.change",
        "buying_route_rule",
        label,
        before={k: current[k] for k in THRESHOLDS} if current else None,
        after={**values, "effective_from": effective_from},
        reason=note,
        rule_version=f"buying_route {label}",
    )
    db.commit()
    return version


def mark_single_source(db: Session, actor: Actor, item_code: str, supplier_code: str | None, reason: str) -> None:
    """Mark an item as bought from one supplier only (or clear the mark with supplier None)."""
    before = db.execute(
        text("select supplier_code from item_single_source where item_code = :i"), {"i": item_code}
    ).scalar()
    if supplier_code is None:
        db.execute(text("delete from item_single_source where item_code = :i"), {"i": item_code})
    else:
        db.execute(
            text(
                "insert into item_single_source (item_code, supplier_code, reason, marked_by) values (:i, :s, :r, :by) "
                "on conflict (item_code) do update set supplier_code = :s, reason = :r, marked_by = :by, marked_at = now()"
            ),
            {"i": item_code, "s": supplier_code, "r": reason, "by": f"{actor.kind}:{actor.id}"},
        )
    audit.record(
        db,
        actor,
        "item.single_source",
        "item",
        item_code,
        before={"supplier": before},
        after={"supplier": supplier_code},
        reason=reason,
    )
    db.commit()


# ---- the facts --------------------------------------------------------------------------------


# Order lines that count as a purchase of an item (ours; the old system's loaded as `order_history` only for an item
# we have not bought ourselves), each with its supplier, price and day (`old`: from the history). `{items}` is the
# comparison on the item code.
_PURCHASES = (
    "select l.item_code, l.uom, po.supplier_code, l.unit_price, (po.created_at at time zone :tz)::date as on_day, "  # noqa: S608
    "po.created_at as at, po.no as po_no, false as old from po_line l join po on po.no = l.po_no "
    "where l.item_code {items} and po.status not in ('draft', 'submitted', 'cancelled') and l.status <> 'cancelled' "
    "and (po.created_at at time zone :tz)::date <= :d "
    "union all "
    "select h.item_code, h.uom, h.supplier_code, h.unit_price, h.ordered_on, h.ordered_on::timestamp at time zone :tz, "
    "h.po_no, true from order_history h where h.item_code {items} and h.supplier_code is not null "
    f"and h.unit_price is not null and h.ordered_on <= :d and {order_history.NO_OWN_PURCHASE}"
)


@dataclass(frozen=True)
class Purchase:
    supplier_code: str
    price: Decimal
    on: date
    old: bool = False  # read from the old system's history, not one of our orders


@dataclass
class Route:
    """The route of one line with what it was based on, and where it buys when it buys directly."""

    choice: br.Choice
    rule: br.RouteRule
    line_value: Decimal | None
    window_value: Decimal | None
    supplier_code: str | None = None
    price: Decimal | None = None


@dataclass(frozen=True)
class _PriceRow:
    """One active price record with its supplier and contract as they stood, for the batch filters below."""

    supplier: str
    uom: str | None
    contract_code: str | None
    price: Decimal | None
    min_qty: Decimal | None
    lead_days: int | None
    valid_from: date | None
    valid_to: date | None
    record_id: int
    location_code: str | None
    region_code: str | None
    supplier_status: str | None
    supplier_name: str | None
    contract_status: str | None
    contract_valid_from: date | None
    contract_valid_to: date | None


@dataclass
class BatchFacts:
    """Everything the preview of a list of lines needs, read once per kind (`load_batch`); the filters are the
    queries' own, applied to the rows in memory so a preview answers exactly as the per-line reads would."""

    as_of: date
    max_window_days: int = 0
    last_purchase: dict[tuple[str, str | None], Purchase] = field(default_factory=dict)
    single_source: dict[str, str] = field(default_factory=dict)
    prices: dict[str, list[_PriceRow]] = field(default_factory=dict)  # by item code
    earlier_daily: dict[tuple[str, date], Decimal] = field(default_factory=dict)  # (item, decided_on) -> saved value
    supplier_status: dict[str, str | None] = field(default_factory=dict)
    supplier_names: dict[str, str | None] = field(default_factory=dict)
    docs: dict[str, DocumentCheck] = field(default_factory=dict)
    contract_max: dict[str, Decimal | None] = field(default_factory=dict)
    contract_used: dict[str, Decimal] = field(default_factory=dict)
    location_region: dict[str, str | None] = field(default_factory=dict)

    def _in_force(self, row: _PriceRow, uom: str | None) -> bool:
        """The price record is for this unit and in force on the batch date (the queries' own test)."""
        return (
            row.uom == uom
            and row.valid_from is not None
            and row.valid_from <= self.as_of
            and (row.valid_to is None or row.valid_to >= self.as_of)
        )

    def _rows(self, item: str, uom: str | None) -> list[_PriceRow]:
        return [r for r in self.prices.get(item, []) if self._in_force(r, uom)]

    def _contract_live(self, row: _PriceRow) -> bool:
        return (
            row.contract_code is not None
            and row.contract_status == "active"
            and row.contract_valid_from is not None
            and row.contract_valid_from <= self.as_of
            and (row.contract_valid_to is None or row.contract_valid_to >= self.as_of)
        )

    def _in_scope(self, row: _PriceRow, location: str | None) -> bool:
        """The scope test of `regions.price_in_scope`, with the location's region from the batch."""
        if location is None:
            return True
        if row.location_code is None and row.region_code is None:
            return True
        if row.location_code == location:
            return True
        region = self.location_region.get(location)
        return region is not None and row.region_code == region

    def contract_options(self, item: str, uom: str | None, location: str | None) -> list[PriceOption]:
        """`sourcing.contract_options` from the batch: in-force contract prices at the location."""
        out: list[PriceOption] = []
        for r in self._rows(item, uom):
            if (
                r.price is None
                or r.contract_code is None
                or r.supplier_status != "active"
                or not self._contract_live(r)
            ):
                continue
            if not self._in_scope(r, location):
                continue
            out.append(
                PriceOption(
                    r.supplier,
                    r.contract_code,
                    Decimal(r.price),
                    Decimal(r.min_qty) if r.min_qty is not None else Decimal(0),
                    r.lead_days,
                    r.valid_to,
                    r.record_id,
                )
            )
        return out

    def scoped_out(self, db: Session, item: str, uom: str | None, location: str | None) -> list[str]:
        """`sourcing.scoped_out` from the batch: in-force contract prices that apply somewhere else, in words."""
        words = regions.names(db)
        live = [
            r
            for r in self._rows(item, uom)
            if r.contract_code is not None and self._contract_live(r) and not self._in_scope(r, location)
        ]
        live.sort(key=lambda r: str(r.contract_code))
        out: list[str] = []
        for r in live:
            where = r.location_code or r.region_code
            label = words.get(where, where) if where is not None else None
            out.append(f"{r.contract_code} applies in {label} only")
        return list(dict.fromkeys(out))

    def active_price_records(self, item: str, uom: str | None, location: str | None) -> list[dict[str, Any]]:
        """`sourcing.active_price_records` from the batch: prices in force for an active supplier, in scope."""
        out: list[dict[str, Any]] = []
        for r in self._rows(item, uom):
            if r.price is None or r.supplier_status != "active" or not self._in_scope(r, location):
                continue
            if r.contract_code is not None and not self._contract_live(r):
                continue
            out.append(
                {
                    "supplier_code": r.supplier,
                    "supplier": r.supplier_name,
                    "contract_code": r.contract_code,
                    "price": r.price,
                    "min_qty": r.min_qty if r.min_qty is not None else 0,
                    "id": r.record_id,
                    "valid_to": r.valid_to,
                    "location_code": r.location_code,
                    "region_code": r.region_code,
                }
            )
        return out

    def on_file_price(
        self, supplier: str, item: str, uom: str | None, qty: Decimal, location: str | None
    ) -> Decimal | None:
        """`Router.price_on_file` from the batch: the supplier's price in force for the item and quantity."""
        options: list[PriceOption] = []
        for r in self._rows(item, uom):
            if r.price is None or r.supplier != supplier or not self._in_scope(r, location):
                continue
            if r.contract_code is not None and not self._contract_live(r):
                continue
            options.append(
                PriceOption(
                    supplier,
                    r.contract_code or "",
                    Decimal(r.price),
                    Decimal(r.min_qty) if r.min_qty is not None else Decimal(0),
                    r.lead_days,
                    r.valid_to,
                )
            )
        pick = pick_contract_price(options, qty)
        return pick.price if pick else None

    def emergency_codes(self, item: str) -> list[str]:
        """The suppliers with an active price record for the item (`Router._emergency_supplier`'s first read)."""
        return sorted({r.supplier for r in self.prices.get(item, [])})

    def earlier_saved(self, item: str, days: int) -> Decimal:
        """What was already decided for the item in the window, from the batch's daily sums (saved part only)."""
        start = self.as_of - timedelta(days=days)
        return sum(
            (v for (it, on), v in self.earlier_daily.items() if it == item and start < on <= self.as_of), Decimal(0)
        )

    def usage(self, code: str) -> ContractUse | None:
        """`orders.contracts.usage` from the batch, or None when the contract was not in the batch."""
        if code not in self.contract_max:
            return None
        return ContractUse(self.contract_max[code], self.contract_used.get(code, Decimal(0)))

    def supplier_name(self, code: str) -> str:
        """`sourcing._supplier_name` from the batch (the code itself when the supplier is not in the batch)."""
        return str(self.supplier_names[code]) if code in self.supplier_names else code


def load_batch(db: Session, lines: list[dict[str, Any]], as_of: date) -> BatchFacts:
    """Read every fact the preview of these lines needs: one query per kind for all their items."""
    batch = BatchFacts(as_of)
    items = sorted({str(ln["item_code"]) for ln in lines if ln.get("item_code")})
    if not items:
        return batch
    for r in db.execute(
        text(
            "select p.supplier_code, p.item_code, p.uom, p.contract_code, p.price, p.min_qty, p.lead_days, "
            "p.valid_from, p.valid_to, p.id, p.location_code, p.region_code, s.status as supplier_status, "
            "coalesce(s.trade_name, s.legal_name) as supplier_name, c.status as contract_status, "
            "c.valid_from as contract_valid_from, c.valid_to as contract_valid_to, c.max_value as contract_max_value "
            "from price_record p left join supplier s on s.code = p.supplier_code "
            "left join contract c on c.code = p.contract_code "
            "where p.item_code = any(:items) and p.status = 'active' order by p.id"
        ),
        {"items": items},
    ):
        row = _PriceRow(
            supplier=str(r[0]),
            uom=r[2],
            contract_code=r[3],
            price=r[4],
            min_qty=r[5],
            lead_days=r[6],
            valid_from=r[7],
            valid_to=r[8],
            record_id=int(r[9]),
            location_code=r[10],
            region_code=r[11],
            supplier_status=r[12],
            supplier_name=r[13],
            contract_status=r[14],
            contract_valid_from=r[15],
            contract_valid_to=r[16],
        )
        batch.prices.setdefault(str(r[1]), []).append(row)
        if r[3] is not None:
            batch.contract_max.setdefault(str(r[3]), r[17])
    for r in db.execute(
        text(
            "select distinct on (item_code, uom) item_code, uom, supplier_code, unit_price, on_day, old "  # noqa: S608
            f"from ({_PURCHASES.format(items='= any(:items)')}) x order by item_code, uom, at desc, po_no desc"
        ),
        {"tz": TZ_NAME, "items": items, "d": as_of},
    ):
        batch.last_purchase[(str(r[0]), r[1])] = Purchase(str(r[2]), Decimal(r[3]), r[4], r[5])
    for item, supplier in db.execute(
        text("select item_code, supplier_code from item_single_source where item_code = any(:items)"), {"items": items}
    ):
        batch.single_source[str(item)] = str(supplier)
    windows: set[int] = set()
    for category in {ln.get("category") for ln in lines}:
        try:
            windows.add(rule_for(db, category, as_of).window_days)
        except RouteError:
            continue  # a line of such a category raises in `decide` exactly as it would without the batch
    batch.max_window_days = max(windows) if windows else 0
    if batch.max_window_days:
        for item, on, total in db.execute(
            text(
                "select rl.item_code, d.decided_on, sum(d.line_value) from sourcing_decision d "
                "join request_line rl on rl.request_no = d.request_no and rl.line_no = d.line_no "
                "where rl.item_code = any(:items) and rl.status <> 'cancelled' and d.decided_on > :start "
                "and d.decided_on <= :d group by rl.item_code, d.decided_on"
            ),
            {"items": items, "start": as_of - timedelta(days=batch.max_window_days), "d": as_of},
        ):
            batch.earlier_daily[(str(item), on)] = Decimal(total) if total is not None else Decimal(0)
    codes = sorted(
        {r.supplier for rows in batch.prices.values() for r in rows}
        | {p.supplier_code for p in batch.last_purchase.values()}
        | set(batch.single_source.values())
    )
    if codes:
        docs: dict[str, list[SupplierDocument]] = {}
        for code, doc_type, expires_on, verified in db.execute(
            text(
                "select supplier_code, doc_type, expires_on, verified from supplier_document "
                "where supplier_code = any(:codes)"
            ),
            {"codes": codes},
        ):
            docs.setdefault(str(code), []).append(SupplierDocument(str(doc_type), expires_on, bool(verified)))
        warn = documents.warn_days(db)
        for code, status, name, gst, msme in db.execute(
            text(
                "select code, status, coalesce(trade_name, legal_name), gst_reg_type, msme_category "
                "from supplier where code = any(:codes)"
            ),
            {"codes": codes},
        ):
            batch.supplier_status[str(code)] = status
            batch.supplier_names[str(code)] = name
            batch.docs[str(code)] = check_documents(required_documents(gst, msme), docs.get(str(code), []), as_of, warn)
        ccodes = sorted(batch.contract_max)
        if ccodes:
            for code, used in db.execute(
                text(
                    "select l.source_ref, coalesce(sum(l.taxable), 0) from po_line l join po on po.no = l.po_no "
                    "where l.source = 'contract' and l.source_ref = any(:codes) and po.status <> 'cancelled' "
                    "and l.status <> 'cancelled' group by l.source_ref"
                ),
                {"codes": ccodes},
            ):
                batch.contract_used[str(code)] = Decimal(used)
    locations = sorted({str(ln["delivery_location"]) for ln in lines if ln.get("delivery_location")})
    if locations:
        for code, region in db.execute(
            text("select code, region_code from location where code = any(:locs)"), {"locs": locations}
        ):
            batch.location_region[str(code)] = region
    return batch


@dataclass
class Router:
    """Decides the routes of the lines of one sourcing run. Lines of the same item decided earlier in the run count
    towards the window, as do the decisions already saved."""

    db: Session
    as_of: date
    _added: dict[str, Decimal] = field(default_factory=dict)
    _histories: dict[str, scoring.History] | None = None
    batch: BatchFacts | None = None

    def preload(self, lines: list[dict[str, Any]]) -> None:
        """Read everything the preview of these lines needs in one query per kind, for a read-only list. The lines
        are still decided one by one in the same order, so the run's own window additions count as they did."""
        self.batch = load_batch(self.db, lines, self.as_of)

    def decide(
        self, line: dict[str, Any], contract_price: Decimal | None, contract_reason: str, emergency: bool
    ) -> Route:
        db, item, qty = self.db, line["item_code"], Decimal(line["qty"])
        rule = rule_for(db, line["category"], self.as_of)
        single = self._single_source(item)
        # a single source that is blocked or whose papers lapsed is not bought from: the line goes on to the other
        # tests and, failing them, to quotation, with the reason on the decision
        single_problem = self.supplier_problem(single) if single else None
        if single_problem:
            single = None
        last = self.last_purchase(item, line["uom"]) if item else None
        loc = line.get("delivery_location")
        last_price = self.price_on_file(last.supplier_code, item, line["uom"], qty, loc) if last else None
        single_price = self._known_price(single, item, line["uom"], qty, last, loc) if single else None
        # the value is the price the line will be bought at when it is known (a contract, the single source), else the
        # requester's estimate, else the item's standard price, else what the last supplier charges now (or charged)
        unit = next(
            (
                Decimal(p)
                for p in (
                    contract_price,
                    single_price,
                    line.get("est_price"),
                    line.get("standard_price"),
                    last_price,
                    last and last.price,
                )
                if p
            ),
            None,
        )
        line_value = round_money(qty * unit) if unit is not None else None
        window = None if line_value is None else line_value + self.earlier_value(item, rule.window_days)
        facts = br.Facts(
            contract=contract_reason if contract_price is not None else None,
            contract_note=contract_reason,
            single_source=single,
            single_source_problem=single_problem,
            emergency=emergency,
            window_value=window,
        )
        if last is not None:
            pace = self._on_time(last.supplier_code)
            facts = replace(
                facts,
                last_supplier=last.supplier_code,
                last_supplier_problem=self.supplier_problem(last.supplier_code),
                days_since_last=(self.as_of - last.on).days,
                last_from_history=last.old,
                on_time=br.on_time_pct(pace.on_time, pace.receipts),
                price_change=br.change_pct(last_price or last.price, last.price),
            )
        choice = br.choose(facts, rule)
        route = Route(choice, rule, line_value, window)
        if choice.route == "single_source" and single:
            route.supplier_code, route.price = single, single_price
        elif choice.route == "reorder" and last:
            route.supplier_code, route.price = last.supplier_code, last_price or last.price
        elif choice.route == "emergency":
            route.supplier_code, route.price = self._emergency_supplier(item, line["uom"], qty, last, loc)
        if item and line_value is not None:
            self._added[item] = self._added.get(item, Decimal(0)) + line_value
        return route

    def earlier_value(self, item: str | None, days: int) -> Decimal:
        """What was already decided for the item in the window (today and the days before it), this run included."""
        if not item:
            return Decimal(0)
        if self.batch is not None and days <= self.batch.max_window_days:
            return self.batch.earlier_saved(item, days) + self._added.get(item, Decimal(0))
        saved = self.db.execute(
            text(
                "select coalesce(sum(d.line_value), 0) from sourcing_decision d join request_line rl "
                "on rl.request_no = d.request_no and rl.line_no = d.line_no where rl.item_code = :i "
                "and rl.status <> 'cancelled' and d.decided_on > :start and d.decided_on <= :d"
            ),
            {"i": item, "start": self.as_of - timedelta(days=days), "d": self.as_of},
        ).scalar_one()
        return Decimal(saved) + self._added.get(item, Decimal(0))

    def last_purchase(self, item: str, uom: str | None) -> Purchase | None:
        """The item's last order line on an approved order (not cancelled), on or before the date: ours or, for a
        company that came from another system, the one loaded as history."""
        if self.batch is not None:
            return self.batch.last_purchase.get((item, uom))
        row = self.db.execute(
            text(
                "select supplier_code, unit_price, on_day, old "  # noqa: S608
                f"from ({_PURCHASES.format(items='= :i')}) x where uom is not distinct from :u "
                "order by at desc, po_no desc limit 1"
            ),
            {"tz": TZ_NAME, "i": item, "u": uom, "d": self.as_of},
        ).first()
        return Purchase(row[0], Decimal(row[1]), row[2], row[3]) if row else None

    def price_on_file(
        self, supplier: str, item: str, uom: str | None, qty: Decimal, location: str | None = None
    ) -> Decimal | None:
        """The supplier's price in force for the item and quantity at the delivery location (a price list or a contract
        that is in force; a regional price only inside its scope, D44)."""
        if self.batch is not None:
            return self.batch.on_file_price(supplier, item, uom, qty, location)
        rows = self.db.execute(
            text(
                "select p.contract_code, p.price, coalesce(p.min_qty, 0), p.lead_days, p.valid_to from price_record p "  # noqa: S608
                "left join contract c on c.code = p.contract_code where p.supplier_code = :s and p.item_code = :i "
                "and p.uom is not distinct from :u and p.status = 'active' and p.valid_from <= :d and (p.valid_to is null or p.valid_to >= :d) "
                "and (p.contract_code is null or (c.status = 'active' and c.valid_from <= :d "
                f"and (c.valid_to is null or c.valid_to >= :d))) and p.price is not null and {regions.price_in_scope('p')} "
                "order by p.id"
            ),
            {"s": supplier, "i": item, "u": uom, "d": self.as_of, "loc": location},
        ).all()
        pick = pick_contract_price(
            [PriceOption(supplier, r[0] or "", Decimal(r[1]), Decimal(r[2]), r[3], r[4]) for r in rows], qty
        )
        return pick.price if pick else None

    def supplier_problem(self, code: str) -> str | None:
        """Why a supplier cannot be bought from today, or None."""
        if self.batch is not None:
            status = self.batch.supplier_status.get(code)
            if status != "active":
                return f"{code} is {status or 'unknown'}"
            docs = self.batch.docs.get(code)
            if docs is not None:
                return None if docs.ok else f"{code}: {'; '.join(docs.blocking)}"
        status = self.db.execute(text("select status from supplier where code = :c"), {"c": code}).scalar()
        if status != "active":
            return f"{code} is {status or 'unknown'}"
        docs = documents.check_supplier(self.db, code, self.as_of)
        return None if docs.ok else f"{code}: {'; '.join(docs.blocking)}"

    def _on_time(self, supplier: str) -> scoring.History:
        if self._histories is None:
            # the old system's deliveries count with ours, so a migrated company has a record from day one (copies:
            # the scoring read is remembered and shared)
            self._histories = dict(scoring.histories(self.db, self.as_of))
            for code, (judged, on_time) in order_history.deliveries(
                self.db, scoring_rules.history_start(self.as_of), self.as_of, TZ_NAME
            ).items():
                h = self._histories.get(code, scoring.History())
                self._histories[code] = replace(h, receipts=h.receipts + judged, on_time=h.on_time + on_time)
        return self._histories.get(supplier, scoring.History())

    def _single_source(self, item: str | None) -> str | None:
        if not item:
            return None
        if self.batch is not None:
            return self.batch.single_source.get(item)
        found = self.db.execute(
            text("select supplier_code from item_single_source where item_code = :i"), {"i": item}
        ).scalar()
        return str(found) if found else None

    def _known_price(
        self, supplier: str, item: str, uom: str | None, qty: Decimal, last: Purchase | None, location: str | None
    ) -> Decimal | None:
        on_file = self.price_on_file(supplier, item, uom, qty, location)
        if on_file is not None:
            return on_file
        return last.price if last and last.supplier_code == supplier else None

    def _emergency_supplier(
        self, item: str | None, uom: str | None, qty: Decimal, last: Purchase | None, location: str | None
    ) -> tuple[str | None, Decimal | None]:
        """In an emergency the last supplier, if it can still be used; otherwise the lowest price on file."""
        if not item:
            return None, None
        if last and self.supplier_problem(last.supplier_code) is None:
            return last.supplier_code, self._known_price(last.supplier_code, item, uom, qty, last, location)
        codes = (
            self.batch.emergency_codes(item)
            if self.batch is not None
            else [
                r[0]
                for r in self.db.execute(
                    text(
                        "select distinct supplier_code from price_record where item_code = :i and status = 'active' order by 1"
                    ),
                    {"i": item},
                )
            ]
        )
        priced = [
            (price, code)
            for code in codes
            if self.supplier_problem(code) is None
            and (price := self.price_on_file(code, item, uom, qty, location)) is not None
        ]
        if not priced:
            return None, None
        price, code = min(priced)
        return code, price
