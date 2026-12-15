"""E262: the formula (recipe) bill of materials, checked against an independent explosion of the ERP's own files.

The oracle below is written from the raw CSVs alone: it reads the ERP's item master, its bills of materials, the stock it
sent and its open orders, and explodes the production plan with its own arithmetic (whole batches, the yield of each
process, components per batch). It never imports `p2p.formulas.mrp`, so a mistake in the engine cannot hide in the check.
"""

from __future__ import annotations

import dataclasses
import uuid
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import ROUND_CEILING, ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import NamedTuple

import lib
from lib import Outcome
from sqlalchemy import text
from sqlalchemy.orm import Session

ID = "E262"
TITLE = "A recipe bill of materials plans whole batches at the process yield, packaging included"
REQUIREMENT = (
    "Stream M: a formula bill is per batch by weight with a yield; MRP rounds the plan to whole batches of good "
    "output and claims every material once per batch; a packaging bill is part of the SKU's own bill"
)
DATASET = lib.ROOT / "data" / "datasets" / "veridian-v1"
QTY = Decimal("0.0001")


def _q(value: Decimal) -> Decimal:
    return value.quantize(QTY)


def _rows(folder: str, name: str) -> list[dict[str, str]]:
    return lib.rows(folder, name, dataset=DATASET)


@dataclass(frozen=True)
class Spec:
    lot: Decimal
    level: int
    make: bool
    batch: Decimal
    yield_pct: Decimal
    uom: str


def _specs() -> dict[str, Spec]:
    """Each planned item: its smallest lot and level from the item master, its batch and yield from its own bill."""
    bill = defaultdict(lambda: (Decimal(0), Decimal(100)))
    for row in _rows("erp", "bom"):
        bill[row["parent_item_code"]] = (
            Decimal(row["batch_qty"] or 0),
            Decimal(row["yield_pct"]),
        )
    return {
        row["code"]: Spec(
            lot=Decimal(row["lot_size_min"] or 0),
            level=int(row["low_level_code"]),
            make=row["make_or_buy"] == "make",
            batch=bill[row["code"]][0],
            yield_pct=bill[row["code"]][1],
            uom=row["base_uom"],
        )
        for row in _rows("erp", "items")
    }


def _stock_counts(specs: dict[str, Spec]) -> tuple[dict[str, Decimal], set[tuple[str, Decimal, str, str]]]:
    factors = {
        (r["item_code"], r["from_uom"], r["to_uom"]): Decimal(r["factor"]) for r in _rows("master", "uom_conversion")
    }
    usable: dict[str, Decimal] = {}
    refused: set[tuple[str, Decimal, str, str]] = set()
    for row in _rows("erp", "stock_on_hand"):
        item, qty = row["item_code"], Decimal(row["qty"])
        base = specs[item].uom
        unit = row["uom"] or base
        factor = Decimal(1) if unit == base else factors.get((item, unit, base))
        if factor is None and (back := factors.get((item, base, unit))):
            factor = Decimal(1) / back
        if qty < 0:
            refused.add((item, qty, unit, "negative"))
        elif factor is None:
            refused.add((item, qty, unit, "unsupported unit"))
        else:
            # These are stock counts, not movements: a later valid count replaces the earlier one.
            usable[item] = (qty * factor).quantize(QTY, rounding=ROUND_HALF_UP)
    return usable, refused


def _safety() -> dict[str, Decimal]:
    return {r["item_code"]: Decimal(r["safety_stock"] or 0) for r in _rows("master", "item_location")}


def _incoming() -> dict[str, list[tuple[date, Decimal]]]:
    out: dict[str, list[tuple[date, Decimal]]] = defaultdict(list)
    for r in _rows("erp", "open_pos"):
        out[r["item_code"]].append((date.fromisoformat(r["promised_date"]), Decimal(r["qty"])))
    return out


def _good(spec: Spec) -> Decimal:
    return _q(spec.batch * spec.yield_pct / 100)


def _planned(spec: Spec, net: Decimal) -> Decimal:
    wanted = max(net, spec.lot)
    if spec.batch <= 0:
        return _q(wanted)
    good = _good(spec)
    return _q((wanted / good).to_integral_value(rounding=ROUND_CEILING) * good)


def _holidays() -> set[date]:
    """The plant's closed days: the central list and Karnataka's, the two lists the platform loads into ref_holiday."""
    days: set[date] = set()
    reference = lib.ROOT / "data" / "reference"
    for name, column in (
        ("holidays_central_2024_2025.csv", None),
        ("holidays_2026_central_gazetted.csv", None),
        ("holidays_state_MH_GJ_KA_2024_2026.csv", "state_code"),
    ):
        path = reference / name
        for row in _csv(path):
            scope = row[column] if column else "central"
            if scope in ("central", "29") and (row.get("type") or "closed") == "closed":
                days.add(date.fromisoformat(row["date"]))
    return days


def _csv(path: Path) -> list[dict[str, str]]:
    import csv

    with path.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def _days_before(day: date, lead: int, holidays: set[date]) -> date:
    """Working days before, Monday to Saturday (the plant's week) less the days it is closed."""
    while lead > 0:
        day -= timedelta(days=1)
        if day.weekday() != 6 and day not in holidays:
            lead -= 1
    return day


def _need_day(claims: list[tuple[Decimal, date]], on_hand: Decimal, keep: Decimal, arrivals: list[tuple[date, Decimal]]) -> date:
    """The day the plan first runs short: the first claim, taken in date order, that the shelf (less the safety stock)
    and the orders promised by then no longer cover; the earliest claim when the shelf covers them all."""
    total = Decimal(0)
    for qty, day in sorted(claims, key=lambda c: c[1]):
        total += qty
        covered = on_hand - keep + sum((q for when, q in arrivals if when <= day), Decimal(0))
        if total > covered:
            return day
    return min(day for _, day in claims)


def oracle() -> list[dict[str, object]]:
    specs = _specs()
    children: dict[str, list[tuple[str, Decimal, Decimal]]] = defaultdict(list)
    for r in _rows("erp", "bom"):
        children[r["parent_item_code"]].append(
            (r["component_item_code"], Decimal(r["qty_per"]), Decimal(r["scrap_pct"]))
        )
    usable, _ = _stock_counts(specs)
    safety, incoming, holidays = _safety(), _incoming(), _holidays()
    leads = {r["code"]: int(r["default_lead_days"]) for r in _rows("erp", "items")}
    claims: dict[str, list[tuple[Decimal, date]]] = defaultdict(list)
    for r in _rows("erp", "production_plan"):
        claims[r["product_code"]].append((Decimal(r["qty"]), date.fromisoformat(r["need_by"])))

    lines: dict[str, dict[str, object]] = {}
    for level in sorted({s.level for s in specs.values()}):
        for code in sorted(c for c in claims if specs[c].level == level):
            spec = specs[code]
            gross = _q(sum((qty for qty, _ in claims[code]), Decimal(0)))
            on_hand = usable.get(code, Decimal(0))
            keep = safety.get(code, Decimal(0))
            need = _need_day(claims[code], on_hand, keep, incoming.get(code, []))
            arrivals = _q(sum((q for day, q in incoming.get(code, []) if day <= need), Decimal(0)))
            net = max(Decimal(0), gross + keep - on_hand - arrivals)
            planned = _planned(spec, _q(net)) if net > 0 else Decimal(0)
            batches = (planned / _good(spec)).to_integral_value(rounding=ROUND_CEILING) if spec.batch > 0 else planned
            order_by = _days_before(need, leads[code], holidays)
            lines[code] = {
                "gross": gross,
                "on_hand": _q(on_hand),
                "incoming": arrivals,
                "net": _q(net),
                "planned": planned,
                "batches": Decimal(batches),
                "need": need,
                "order_by": order_by,
            }
            if spec.make and planned > 0:
                for component, per_batch, scrap in children[code]:
                    claims[component].append((batches * per_batch * (1 + scrap / 100), order_by))
    return [{"item": code, **figures} for code, figures in lines.items()]


class VeridianFixture(NamedTuple):
    slug: str
    db: Session


def build_fixture(ctx: lib.Ctx) -> VeridianFixture:
    cached = ctx.cache.get("veridian-e262")
    if isinstance(cached, VeridianFixture):
        return cached
    from p2p.platform import demo, routing, tenants

    if not (DATASET / "manifest.json").is_file():
        problems = demo.company("veridian").build(DATASET)
        if problems:
            raise AssertionError("the veridian dataset is not as designed: " + "; ".join(problems))
    slug = f"a17veridian{uuid.uuid4().hex[:6]}"
    from p2p.formulas.calendar import pin_today

    # the reset's opening order is bought on the day and promised for 4 Dec (the profile): made on the evals' usual day,
    # 6 Nov, its line is due 27 Nov and a promise 6 working days later is refused. The reset runs on the profile's own
    # story day, 23 Nov (its demand days count from it).
    pin_today(date(2026, 11, 23))
    company = demo.company("veridian")
    policy = company.data.get("autopilot_policy")
    if policy:  # written for the person-confirmed flow: the Autopilot is published off, so it sets stock aside and buys nothing
        company = dataclasses.replace(company, data={**company.data, "autopilot_policy": {**policy, "enabled": False}})
    try:
        demo.reset_company(company, DATASET, credentials=None, slug=slug, state="setup", with_mrp=True)
    except Exception:
        # A failed reset can already have committed logins, which are unique across eval tenants.
        tenants.drop_tenant(slug)
        raise
    finally:
        pin_today(lib.TODAY)
    fixture = VeridianFixture(slug, Session(routing.engine_for(slug)))
    ctx.cache["veridian-e262"] = fixture
    return fixture


def _check_stock_counts(out: Outcome, db: Session, lines: dict) -> None:
    usable, refused = _stock_counts(_specs())
    if refused != {
        ("RM-MAIDA", Decimal(2), "MTS", "unsupported unit"),
        ("RM-SUGAR", Decimal(-1), "KGS", "negative"),
    }:
        out.find("high", f"the oracle refused unexpected stock counts: {sorted(refused)}")
    rejected = db.execute(
        text("select key, reason from erp_sync_record where entity = 'stock' and outcome = 'rejected'")
    ).all()
    reasons = {key: reason or "" for key, reason in rejected}
    maida = reasons.get("RM-MAIDA@PLT-BLR", "")
    if (
        len(rejected) != 2
        or not all(word in maida for word in ("MTS", "KGS", "conversion"))
        or "negative" not in reasons.get("RM-SUGAR@PLT-BLR", "")
    ):
        out.find("high", f"the ERP did not refuse both bad stock counts for the right reasons: {rejected}")
    for code, qty in {"RM-MAIDA": Decimal(2000), "RM-SUGAR": Decimal(700)}.items():
        if usable.get(code) != qty or Decimal(str(lines.get(code, {}).get("usable_on_hand", 0))) != qty:
            out.find("high", f"{code} must keep the valid stock count of {qty} KGS")


def run(ctx: lib.Ctx) -> Outcome:
    from p2p.mrp import service
    from p2p.platform import users
    from p2p.platform.sod import user

    out = Outcome(True)
    slug, db = build_fixture(ctx)
    planner = users.user_id_by_email(slug, "planner@veridian.example")
    assert planner
    made = service.run(db, user(planner), today=lib.TODAY)

    expected = {line["item"]: line for line in oracle()}
    lines = {line["item_code"]: line for line in made["lines"]}
    _check_stock_counts(out, db, lines)
    if set(lines) != set(expected):
        out.find(
            "high",
            f"the run has {len(lines)} items, the oracle {len(expected)}: {sorted(set(expected) ^ set(lines))}",
        )
    for code, want in sorted(expected.items()):
        got = lines.get(code)
        if got is None:
            continue
        for key, field in (
            ("gross", "gross"),
            ("net", "net"),
            ("planned", "planned_qty"),
            ("on_hand", "usable_on_hand"),  # `on_hand` is the part of the shelf the plan takes; the shelf is `usable_on_hand`
            ("incoming", "incoming"),
        ):
            if Decimal(str(got[field])) != want[key]:
                out.find("high", f"{code} {field}: engine {got[field]}, oracle {want[key]}")
        if got["order_by"] != want["order_by"].isoformat():
            out.find(
                "high",
                f"{code} order_by: engine {got['order_by']}, oracle {want['order_by']}",
            )

    # the arithmetic the recipe exists for, stated as figures a person can read (gross = what the batches take,
    # planned = what is left short after the shelf and the incoming orders)
    cases = {
        "FG-CC-75": (
            Decimal(900),
            Decimal(960),
            Decimal(8),
        ),  # 7.5 batches of 120 good cases -> 8
        "FG-BT-150": (Decimal(520), Decimal(576), Decimal(6)),  # 5.4 batches of 96 -> 6
        "SF-CC": (
            Decimal(1800),
            Decimal(1920),
            Decimal(8),
        ),  # 8 x 225 kg dough -> 7.5 batches of 240 kg -> 8
        "PK-CART-CC": (
            Decimal(24120),
            Decimal(14120),
            None,
        ),  # 8 batches x 3000 cartons + 0.5% scrap
        "PK-LAM-CC": (
            Decimal("355.52"),
            Decimal("255.52"),
            None,
        ),  # 8 x 44 kg + 1% scrap
        "PK-TRAY": (
            Decimal(2675),
            Decimal(2075),
            None,
        ),  # the four SKUs' trays, per batch
    }
    for code, (gross, planned, batches) in cases.items():
        got = lines.get(code)
        if got is None:
            out.find("high", f"{code} is missing from the run")
            continue
        if Decimal(str(got["gross"])) != gross:
            out.find(
                "high",
                f"{code} gross {got['gross']}, the hand-worked answer is {gross}",
            )
        if Decimal(str(got["planned_qty"])) != planned:
            out.find(
                "high",
                f"{code} planned {got['planned_qty']}, the hand-worked answer is {planned}",
            )
        if batches is not None:
            spec = _specs()[code]
            started = Decimal(str(got["planned_qty"])) / _good(spec)
            if started != batches:
                out.find(
                    "high",
                    f"{code} starts {started} batches, the hand-worked answer is {batches}",
                )

    out.metrics = {
        "items": len(lines),
        "short": sum(1 for line in made["lines"] if Decimal(str(line["planned_qty"])) > 0),
        "cc_cases": lines.get("FG-CC-75", {}).get("planned_qty"),
        "cc_dough": lines.get("SF-CC", {}).get("planned_qty"),
        "cc_cartons": lines.get("PK-CART-CC", {}).get("gross"),
    }
    return out
