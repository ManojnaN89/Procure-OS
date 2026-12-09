"""How the buy lines of an MRP run would be bought, before anything is released: each line's estimate (contract, else
last price paid, else standard price), the buying route the versioned rule gives it as sourcing would, the suppliers
likely to be asked and the last price paid. Read only; every number is worked out here, never in the screen."""

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.formulas import buying_route as br
from p2p.formulas.money import format_inr, round_money
from p2p.formulas.words import count
from p2p.mrp import release_guard
from p2p.orders.quotes import last_paid
from p2p.platform import input_policy
from p2p.requests import estimates
from p2p.sourcing import route as buying_route
from p2p.sourcing import service as sourcing

ZERO = Decimal("0.00")
LAKH = Decimal(100000)


def rupees(value: Decimal) -> str:
    """A threshold as a person says it: 'Rs 25,000', 'Rs 2 lakh', 'Rs 2.5 lakh'."""
    if value >= LAKH and (value / LAKH) == (value / LAKH).quantize(Decimal("0.01")):
        return f"Rs {(value / LAKH).normalize():f} lakh"
    return "Rs " + format_inr(value, symbol=False).removesuffix(".00")


def short_name(name: str | None, code: str) -> str:
    """The first word of a supplier's name ('Vantara Conductors Private Limited' is 'Vantara')."""
    words = (name or "").split()
    return words[0] if words else code


STEP_LABELS = {"rfq": "Create RFQ", "single_source": "Ask Manager", "emergency": "Ask Manager"}  # else "Create PO"
STEP_ORDER = ("Create RFQ", "Ask Manager", "Create PO")


def first_step(steps: Iterable[str]) -> str:
    """The one step a request shows when its lines go different ways: the first in the order RFQ, Manager, order."""
    found = set(steps)
    return next(step for step in STEP_ORDER if step in found)


def next_step(kind: str) -> str:
    """The buyer's next step for a line bought this way, as the requisition page and the dashboard name it."""
    return STEP_LABELS.get(kind, "Create PO")


@dataclass(frozen=True)
class Route:
    kind: str  # the buying route; manual when nobody can be bought from directly
    quotes: int
    supplier: str | None
    contract: str | None
    label: str
    reason: str

    @property
    def step(self) -> str:
        return next_step(self.kind)

    @property
    def group(self) -> str:
        return "|".join((self.kind, str(self.quotes), self.supplier or "", self.contract or ""))

    def as_json(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "quotes": self.quotes,
            "supplier": self.supplier,
            "contract": self.contract,
            "label": self.label,
            "reason": self.reason,
            "step": self.step,
            "group": self.group,
        }


def describe(outcome: sourcing.LineOutcome, rule: br.RouteRule, supplier: str | None) -> Route:
    """The route of a line in words, its thresholds read from the rule version that decided it."""
    kind, quotes = outcome.route or "rfq", int(outcome.min_quotes or 0)
    if kind == "contract":
        label = " · ".join(p for p in ("Contract, no RFQ", supplier, outcome.contract_code) if p)
        return Route(
            kind, 0, supplier, outcome.contract_code, label, "PO goes by itself at the contract price, no quotes"
        )
    if kind == "rfq":
        two, three = rupees(rule.two_quotes_from), rupees(rule.three_quotes_above)
        if quotes >= 3:
            reason = f"value above {three} needs 3 competing quotes"
        elif quotes == 2:
            reason = f"{two} to {three} needs 2 competing quotes"
        else:
            recent = next((c for c in outcome.checks if c.test == "reorder.recent"), None)
            why = (
                f"a direct reorder needs a price paid in the last {rule.reorder_within_days} days, and none was"
                if recent is None or not recent.passed
                else "a direct reorder was not allowed: "
                + "; ".join(c.detail for c in outcome.checks if c.test.startswith("reorder.") and not c.passed)
            )
            reason = f"under {two}; {why}"
        return Route(kind, quotes, None, None, f"RFQ to {count(quotes, 'supplier')}", reason)
    if kind == "single_source":
        reason = "the item is bought from one supplier only" + (
            ", with the approver?s agreement" if outcome.needs_agreement else ""
        )
        label = " · ".join(p for p in ("Single source", supplier) if p)
    elif kind == "emergency":  # only a request marked emergency (never from MRP)
        reason = "an emergency is bought directly with the approver?s agreement"
        label = " · ".join(p for p in ("Emergency buy", supplier) if p)
    else:  # reorder
        reason = (
            f"under {rupees(rule.reorder_below)}, bought in the last {rule.reorder_within_days} days from a "
            "supplier who delivers on time, at a steady price"
        )
        label = " · ".join(p for p in ("Direct reorder", supplier) if p)
    if outcome.method == "manual":
        return Route("manual", 0, supplier, None, label, reason + "; no supplier and price on file: a buyer sources it")
    return Route(kind, 0, supplier, None, label, reason)


def no_recent_price(outcome: sourcing.LineOutcome) -> bool:
    """An RFQ only because no price was paid recently: its value was small enough for a direct reorder."""
    passed = {c.test: c.passed for c in outcome.checks}
    return outcome.route == "rfq" and passed.get("reorder.value", False) and not passed.get("reorder.recent", True)


@dataclass
class Buying:
    """The run's buy lines with what each will cost and how it will be bought, and the figures the page shows."""

    lines: dict[int, dict[str, Any]]  # line_no -> the fields added to that line
    in_stock: list[int]  # buy lines nothing has to be bought for

    def total(self) -> Decimal:
        return sum((Decimal(f["estimate_value"]) for f in self.lines.values() if f["estimate_value"]), ZERO)

    def groups(self) -> list[dict[str, Any]]:
        """One row per way of buying, in the order the page reads them: contract, direct, then RFQs by quotes needed."""
        found: dict[str, dict[str, Any]] = {}
        for line_no, fields in self.lines.items():
            route = fields["route"]
            group = found.setdefault(route["group"], {**route, "lines": [], "value": ZERO})
            group["lines"].append(line_no)
            group["value"] += Decimal(fields["estimate_value"] or 0)
        order = {"contract": 0, "single_source": 1, "reorder": 2, "manual": 3, "rfq": 4}
        rows = sorted(found.values(), key=lambda g: (order.get(g["kind"], 9), -g["quotes"], g["label"]))
        return [{**g, "value": str(g["value"])} for g in rows]

    def summary(self) -> dict[str, Any]:
        def part(kinds: set[str]) -> tuple[list[dict[str, Any]], Decimal]:
            chosen = [f for f in self.lines.values() if f["route"]["kind"] in kinds]
            return chosen, sum((Decimal(f["estimate_value"] or 0) for f in chosen), ZERO)

        contract, contract_value = part({"contract"})
        direct, direct_value = part({"single_source", "reorder", "manual"})
        rfq, rfq_value = part({"rfq"})
        return {
            "total": str(self.total()),
            "lines": len(self.lines),
            "in_stock": len(self.in_stock),
            "unpriced": sum(1 for f in self.lines.values() if f["estimate_value"] is None),
            "contract": {
                "lines": len(contract),
                "value": str(contract_value),
                "suppliers": sorted({f["route"]["supplier"] for f in contract if f["route"]["supplier"]}),
            },
            "direct": {"lines": len(direct), "value": str(direct_value)},
            "rfq": {
                "lines": len(rfq),
                "value": str(rfq_value),
                # sourcing makes one RFQ per category at a delivery place (D44); a run is for one place
                "count": len({f["category"] for f in rfq}),
                "basis": "one RFQ per category, as sourcing groups them",
            },
            "groups": self.groups(),
        }


def preview(db: Session, snapshot: dict[str, Any], lines: list[dict[str, Any]], location: str) -> Buying:
    """The buy lines of a stored run, sized and estimated as its release will (`release_guard.purchase_groups`) and
    routed as sourcing will route them (`sourcing.service._decide`), on the run's own business date."""
    buys = [line for line in lines if line["make_or_buy"] == "buy"]
    short = [line for line in buys if Decimal(line["planned_qty"]) > 0 and line.get("pegs")]
    found = Buying({}, [line["line_no"] for line in buys if Decimal(line["planned_qty"]) <= 0])
    if not short:
        return found
    as_of = date.fromisoformat(str(snapshot.get("business_date") or snapshot.get("today")))
    items = release_guard.items(db, sorted({line["item_code"] for line in short}), location)
    categories = _categories(db, [line["item_code"] for line in short])
    paid = last_paid(db, [line["item_code"] for line in short])
    whole = {item["code"] for item in snapshot.get("items", []) if item.get("whole_numbers_only")}
    inputs = input_policy.load(db)
    router = buying_route.Router(db, as_of)
    for line in short:
        code = line["item_code"]
        item = items.get(code)
        sized = release_guard.purchase_groups(line, item, inputs, code in whole) if item else None
        if item is None or sized is None:
            continue
        unit, groups = sized
        qty = sum((q for q, _ in groups), Decimal(0))
        estimate = estimates.for_item(db, code, unit, qty, as_of, item["standard_price"], location)
        value = sum(
            (
                round_money(q * e.price)
                for q, _ in groups
                if (e := estimates.for_item(db, code, unit, q, as_of, item["standard_price"], location))
            ),
            ZERO,
        )
        outcome, route, likely = route_of(
            db,
            router,
            {
                "line_no": line["line_no"],
                "item_code": code,
                "name": line["item_name"],
                "qty": qty,
                "uom": unit,
                "est_price": estimate.price if estimate else None,
                "standard_price": item["standard_price"],
                "category": categories.get(code),
                "delivery_location": location,
            },
            as_of,
        )
        last = paid.get(code)
        found.lines[line["line_no"]] = {
            "purchase_qty": str(qty),
            "purchase_uom": unit,
            "estimate_unit": str(estimate.price) if estimate else None,
            "estimate_value": str(value) if estimate else None,
            "estimate_source": estimate.source if estimate else None,
            "route": route.as_json(),
            "route_rule": outcome.route_rule,
            "likely_suppliers": likely,
            "last_paid": str(last[0]) if last else None,
            "category": categories.get(code),
            "late": bool(line.get("order_by")) and str(line["order_by"]) < as_of.isoformat(),
            "no_recent_price": no_recent_price(outcome),
        }
    return found


def likely_suppliers(
    db: Session,
    code: str | None,
    unit: str | None,
    as_of: date,
    location: str | None,
    batch: buying_route.BatchFacts | None = None,
) -> tuple[list[str], dict[str, str]]:
    """The suppliers with a price in force for the item at the place, cheapest first, by short name ('(contract)' marks
    a contract price), and the short name of each supplier code."""
    if not code:
        return [], {}
    records = sorted(
        batch.active_price_records(code, unit, location)
        if batch
        else sourcing.active_price_records(db, code, unit, as_of, location),
        key=lambda r: (Decimal(r["price"]), r["supplier_code"]),
    )
    names = {r["supplier_code"]: short_name(r["supplier"], r["supplier_code"]) for r in records}
    likely = list(
        dict.fromkeys(names[r["supplier_code"]] + (" (contract)" if r["contract_code"] else "") for r in records)
    )
    return likely, names


def supplier_word(db: Session, code: str | None, names: dict[str, str] | None = None) -> str | None:
    """A supplier's short name, from the names already read or from the supplier table."""
    if not code:
        return None
    return (names or {}).get(code) or short_name(_supplier_name(db, code), code)


def route_of(
    db: Session, router: buying_route.Router, line: dict[str, Any], as_of: date, *, emergency: bool = False
) -> tuple[sourcing.LineOutcome, Route, list[str]]:
    """The route sourcing would give a line now (`sourcing.service._decide`, the versioned rule), in words, with the
    suppliers likely to be asked. `line` has the fields sourcing reads: line_no, item_code, name, qty, uom, est_price,
    standard_price, category and delivery_location. Read only."""
    batch = router.batch if router.batch is not None and router.batch.as_of == as_of else None
    outcome = sourcing._decide(db, router, line, emergency, as_of, allow_best_vendor=False)
    likely, names = likely_suppliers(db, line["item_code"], line["uom"], as_of, line.get("delivery_location"), batch)
    code = outcome.supplier_code
    supplier: str | None
    if batch is not None and code:
        supplier = names.get(code) or short_name(batch.supplier_names.get(code), code)
    else:
        supplier = supplier_word(db, code, names)
    return outcome, describe(outcome, buying_route.rule_for(db, line.get("category"), as_of), supplier), likely


def _categories(db: Session, codes: list[str]) -> dict[str, str | None]:
    rows = db.execute(text("select code, category_code from item where code = any(:c)"), {"c": codes})
    return {str(r[0]): r[1] for r in rows}


def _supplier_name(db: Session, code: str | None) -> str | None:
    found = db.execute(
        text("select coalesce(trade_name, legal_name) from supplier where code = :c"), {"c": code}
    ).scalar()
    return str(found) if found else None
