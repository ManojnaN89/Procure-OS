"""The ERP's own files for the MRP flow, and the worked answer the platform's MRP is checked against.

    python -I datagen/generator/company_profile.py apex      # writes data/datasets/apex-v1/erp/

Five of the six files are what the plant's ERP sends: its item master, the bills of materials, the usable stock on hand,
the acknowledged open orders and the production plan. The sixth, mrp_expected.csv, is not ERP data: it is the answer this
generator works out for itself, in plain Decimal steps level by level, so the platform's MRP engine is checked against
figures it did not produce.

A company that buys its finished goods (Brightwave's laptops and joiner kits) has no bills of materials: `bom.csv` is
written with its header and no rows, and each plan line is netted as a bought item with nothing below it.

A **formula bill** (a recipe) says how much of each material one batch of the parent takes, what one batch holds before
the process loses its yield, and what share of it comes out good. It is the same columns as an assembly bill plus
`bom_type,batch_qty,yield_pct`; the arithmetic is below.

The arithmetic, one item at a time (contract §5):
    gross    = the plan's quantity, or the parents' batches started x quantity per batch x (1 + scrap%)
    on_hand  = usable only (quarantine and blocked never cover a need), less what the demo's opening request holds
    incoming = acknowledged orders promised on or before the need date
    net      = max(0, gross + safety - on_hand - incoming)
    planned  = 0 when net is 0, else max(net, the item's smallest lot), raised to whole batches of good output when the
               item is made to a formula bill (a batch of `batch_qty` at `yield_pct` gives `batch_qty x yield%` good units)
    batches  = planned / (batch_qty x yield%), a whole number; the quantity itself for an assembly bill
    order_by = the need date less the lead time, counted in the plant's own working days

The plant's working days are the ones the platform uses (`platform/reference.calendar_for_location`): the working week
of the place in the profile (Chakan runs Monday to Saturday) less the central and its state's closed holidays, read from
the same two lists in data/reference. A child is needed on its parent's order date, so the calendar moves the whole
explosion, not just the item it starts from.

A part both pumps need is one line, at the earlier of their need dates, with both claims added: an item is netted after
every parent has claimed it, which is what its level is for. Quantities are written with four decimals, as the platform
keeps them; stock and safety are the store's after `demo reset`, so the ERP and the platform agree.
"""

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import ROUND_CEILING, Decimal
from pathlib import Path
from typing import Any

from master_files import REPO, read, write_csv

REFERENCE = REPO / "data" / "reference"
# the holiday lists the platform loads into ref_holiday, and the column that says whose holiday a row is
HOLIDAY_FILES = {
    "holidays_central_2024_2025.csv": None,
    "holidays_2026_central_gazetted.csv": None,
    "holidays_2027_central_gazetted.csv": None,
    "holidays_state_MH_GJ_KA_2024_2026.csv": "state_code",
}

QTY = Decimal("0.0001")
# the contract's columns, in its order (§2 of planning/handoff/erp-mrp-contracts.md)
ITEMS = [
    "code", "name", "description", "category_code", "kind", "base_uom", "purchase_uom", "moq",
    "standard_price", "default_lead_days", "make_or_buy", "lot_size_min", "low_level_code",
]  # fmt: skip
BOM = [
    "parent_item_code", "version", "effective_from", "status", "line_no", "component_item_code", "qty_per", "uom",
    "scrap_pct", "bom_type", "batch_qty", "yield_pct",
]  # fmt: skip
STOCK = ["item_code", "location_code", "qty", "uom"]
OPEN_POS = [
    "po_no",
    "supplier_code",
    "location_code",
    "item_code",
    "qty",
    "uom",
    "price",
    "promised_date",
    "status",
]
PLAN = ["order_no", "product_code", "qty", "need_by", "location_code", "reason"]
EXPECTED = [
    "item_code", "level", "make_or_buy", "need_date", "gross", "on_hand", "incoming", "safety", "net",
    "planned_qty", "order_by", "uom",
]  # fmt: skip
FILES = {
    "items": ITEMS,
    "bom": BOM,
    "stock_on_hand": STOCK,
    "open_pos": OPEN_POS,
    "production_plan": PLAN,
    "mrp_expected": EXPECTED,
}


def _q(value: Decimal) -> str:
    """A quantity as the platform keeps it: four places."""
    return f"{value.quantize(QTY)}"


def _day(value: date) -> str:
    return value.isoformat()


def write(profile: Any, out: Path) -> dict[str, int]:
    """The six files, under out/erp/, and how many rows each has."""
    folder = out / "erp"
    written = {
        "items": _master(profile),
        "bom": _bom(profile),
        "stock_on_hand": _stock(profile),
        "open_pos": _open_pos(profile),
        "production_plan": _plan(profile),
        "mrp_expected": _answer(profile),
    }
    for name, rows in written.items():
        write_csv(folder / f"{name}.csv", FILES[name], rows)
    return {name: len(rows) for name, rows in written.items()}


def write_full(profile: Any, out: Path, *, exported_at: datetime) -> dict[str, int]:
    """Opt in to the full connector export without changing the legacy file contract."""
    import erp_full_export

    return erp_full_export.write(profile, out, exported_at=exported_at)


# ---- the ERP's five files --------------------------------------------------------------------


def _facts(profile: Any) -> dict[str, dict[str, Any]]:
    """Each item of the plan: its unit, price and lead time from the item master, and how MRP treats it.

    A plan item may give its own `lead`: the ERP's planning lead time, which for a bought finished good is the
    distributor's delivery time and is often longer than the lead the item was bought on before.
    """
    master = {item["code"]: item for item in profile["items"]}
    return {
        code: {
            "code": code,
            "uom": master[code]["unit"],
            "price": master[code]["price"],
            "lead": int(facts.get("lead", master[code]["lead"])),
            "make_or_buy": facts["make_or_buy"],
            "level": int(facts["low_level"]),
            "lot": Decimal(str(facts["lot"])),
            "batch": Decimal(str(facts["batch"])) if facts.get("batch") else Decimal(0),
            "yield_pct": Decimal(str(facts.get("yield", 100))),
        }
        for code, facts in profile["mrp"]["items"].items()
    }


def _master(profile: Any) -> list[dict[str, str]]:
    """The item master as the ERP sends it: what each item is, its unit and price, and how it is planned."""
    master = {item["code"]: item for item in profile["items"]}
    rows = []
    for code, facts in _facts(profile).items():
        item, bought = master[code], facts["make_or_buy"] == "buy"
        rows.append(
            {
                "code": code,
                "name": item["name"],
                "description": item["description"],
                "category_code": item["category"],
                "kind": item.get("kind", "goods"),
                "base_uom": item["unit"],
                "purchase_uom": item["unit"],
                "moq": str(int(facts["lot"])) if bought else "1",
                "standard_price": item["price"],
                "default_lead_days": str(facts["lead"]),
                "make_or_buy": facts["make_or_buy"],
                "lot_size_min": _q(facts["lot"]),
                "low_level_code": str(facts["level"]),
            }
        )
    return rows


def _bills(profile: Any) -> dict[str, list[dict[str, Any]]]:
    mrp, facts = profile["mrp"], _facts(profile)
    bills = {parent: list(lines) for parent, lines in (mrp.get("bom") or {}).items()}
    if mrp.get("use_input_boms"):
        for parent, component, qty, unit in profile["inputs"]["bom"]["rows"]:
            if unit != facts[component]["uom"]:
                raise ValueError(f"{parent}: the BOM unit for {component} must match its item master")
            bills.setdefault(parent, []).append({"component": component, "qty_per": qty, "scrap": "0"})
    return bills


def _bom(profile: Any) -> list[dict[str, str]]:
    """One line per component of each parent, in the parent's own line order; none when nothing is made."""
    mrp, facts = profile["mrp"], _facts(profile)
    rows: list[dict[str, str]] = []
    for parent, lines in _bills(profile).items():
        facts_of = facts[parent]
        for line_no, line in enumerate(lines, start=1):
            formula = facts_of["batch"] > 0
            rows.append(
                {
                    "parent_item_code": parent,
                    "version": str(mrp["bom_version"]),
                    "effective_from": str(mrp["bom_effective_from"]),
                    "status": str(mrp["bom_status"]),
                    "line_no": str(line_no),
                    "component_item_code": line["component"],
                    "qty_per": _q(Decimal(str(line["qty_per"]))),
                    "uom": facts[line["component"]]["uom"],
                    "scrap_pct": _q(Decimal(str(line["scrap"]))),
                    "bom_type": "formula" if formula else "assembly",
                    "batch_qty": _q(facts_of["batch"]) if formula else "",
                    "yield_pct": _q(facts_of["yield_pct"]),
                }
            )
    return rows


def _usable(profile: Any) -> dict[str, Decimal]:
    """What the store can put against a need: the demo's opening count less the lots it holds back, or, for an item it
    does not count, the closing stock less what history left in quarantine or blocked."""
    block = profile.data.get("demo_stock") or {}
    counted = {code: Decimal(str(qty)) for code, qty in (block.get("items") or {}).items()}
    held: dict[str, Decimal] = defaultdict(Decimal)
    for row in profile.data.get("held") or []:
        held[row[1]] += Decimal(str(row[5]))
    usable = {}
    for item in profile["items"]:
        if "on_hand" not in item:
            continue  # not stocked: a made item, or a service
        if item["code"] in counted:
            out = sum(Decimal(str((block.get(kind) or {}).get(item["code"], 0))) for kind in ("quarantine", "blocked"))
            usable[item["code"]] = counted[item["code"]] - out
        else:
            usable[item["code"]] = Decimal(str(item["on_hand"])) - held[item["code"]]
    return usable


def _safety(profile: Any) -> dict[str, Decimal]:
    """The safety stock the plant keeps: what the demo sets on the shelf, else the item's own min-max row."""
    block = profile.data.get("demo_stock") or {}
    safety = {}
    for item in profile["items"]:
        if "reorder" in item and len(item["reorder"]) > 2:
            safety[item["code"]] = Decimal(str(item["reorder"][2]))
    safety.update({code: Decimal(str(qty)) for code, qty in (block.get("safety") or {}).items()})
    return safety


def _set_aside(profile: Any, code: str, usable: Decimal, keep: Decimal) -> Decimal:
    """What the demo's own opening request has already set aside at the plant: the store check gives it the stock above
    the safety stock, up to its quantity. MRP nets free stock (G4), so that much is not there for the plan."""
    order = profile.data.get("demo_order") or {}
    if order.get("item") != code or order.get("location") != str(profile["mrp"]["plant"]):
        return Decimal(0)
    return min(Decimal(str(order["qty"])), max(usable - keep, Decimal(0)))


def _incoming(profile: Any) -> dict[str, list[tuple[date, Decimal]]]:
    """Acknowledged orders by item, with the day each is promised."""
    promised: dict[str, list[tuple[date, Decimal]]] = defaultdict(list)
    for row in profile["mrp"].get("open_pos") or []:
        promised[row["item"]].append((date.fromisoformat(str(row["promised"])), Decimal(str(row["qty"]))))
    return promised


def _demo_refusals(profile: Any) -> list[dict[str, Any]]:
    """Rows the demo plants in ERP files for the platform to refuse; the oracle never reads them as stock."""
    return list((profile.data.get("demo_refusals") or {}).get("stock_on_hand") or [])


def _stock(profile: Any) -> list[dict[str, str]]:
    """Usable stock on hand at the plant, item by item: quarantine and blocked lots are not stock the planner can use."""
    plant = str(profile["mrp"]["plant"])
    usable, facts = _usable(profile), _facts(profile)
    rows = [
        {
            "item_code": item["code"],
            "location_code": plant,
            "qty": _q(usable[item["code"]]),
            "uom": facts[item["code"]]["uom"],
        }
        for item in profile["items"]
        if item["code"] in profile["mrp"]["items"] and usable.get(item["code"], Decimal(0)) > 0
    ]
    rows += [
        {"item_code": str(row["item_code"]), "location_code": plant, "qty": str(row["qty"]), "uom": str(row["uom"])}
        for row in _demo_refusals(profile)
    ]
    return rows


def _open_pos(profile: Any) -> list[dict[str, str]]:
    """The acknowledged orders a supplier has promised a date for."""
    mrp, facts = profile["mrp"], _facts(profile)
    return [
        {
            "po_no": row["po_no"],
            "supplier_code": row["supplier"],
            "location_code": str(mrp["plant"]),
            "item_code": row["item"],
            "qty": _q(Decimal(str(row["qty"]))),
            "uom": facts[row["item"]]["uom"],
            "price": row["price"],
            "promised_date": str(row["promised"]),
            "status": "acknowledged",
        }
        for row in mrp.get("open_pos") or []
    ]


def _plan(profile: Any) -> list[dict[str, str]]:
    """The production plan the MRP run explodes."""
    mrp = profile["mrp"]
    return [
        {
            "order_no": row["order_no"],
            "product_code": row["product"],
            "qty": _q(Decimal(str(row["qty"]))),
            "need_by": str(row["need_by"]),
            "location_code": str(mrp["plant"]),
            "reason": row["reason"],
        }
        for row in mrp["plan"]
    ]


# ---- the worked answer -----------------------------------------------------------------------


@dataclass(frozen=True)
class Calendar:
    """A place's working week and the days it is closed, as the platform's own calendar reads them."""

    weekly_off: frozenset[int]
    holidays: frozenset[date]

    def is_working(self, day: date) -> bool:
        return day.weekday() not in self.weekly_off and day not in self.holidays


def _holidays(state_code: str) -> set[date]:
    """The days the place is closed: the central list and its state's, closed rows only (a half day still works)."""
    days = set()
    for name, column in HOLIDAY_FILES.items():
        path = REFERENCE / name
        if not path.is_file():
            continue
        for row in read(path):
            scope = row[column] if column else "central"
            if scope in ("central", state_code) and (row.get("type") or "closed") == "closed":
                days.add(date.fromisoformat(row["date"]))
    return days


def _calendar(profile: Any) -> Calendar:
    """The working days of the plant the plan is made at: its working week and its states' holidays."""
    plant = str(profile["mrp"]["plant"])
    place = next(where for where in profile.places if where["code"] == plant)
    saturday = "sat" in str(place["working_days"]).lower()
    return Calendar(
        weekly_off=frozenset({6}) if saturday else frozenset({5, 6}),
        holidays=frozenset(_holidays(str(place["state_code"]))),
    )


def _days_before(day: date, lead: int, calendar: Calendar) -> date:
    """The order date: `lead` working days of the plant's calendar earlier."""
    left = max(lead, 0)
    while left > 0:
        day -= timedelta(days=1)
        if calendar.is_working(day):
            left -= 1
    return day


def _answer(profile: Any) -> list[dict[str, str]]:
    """The whole run worked out level by level: the plan, then each level of the bill of materials."""
    mrp, facts, calendar = profile["mrp"], _facts(profile), _calendar(profile)
    usable, safety, promised = _usable(profile), _safety(profile), _incoming(profile)
    children: dict[str, list[tuple[str, Decimal, Decimal]]] = defaultdict(list)
    for parent, lines in _bills(profile).items():
        for line in lines:
            children[parent].append(
                (
                    line["component"],
                    Decimal(str(line["qty_per"])),
                    Decimal(str(line["scrap"])),
                )
            )

    # what each item is claimed for: a quantity and the day it is wanted, from the plan or from a parent's order date
    claims: dict[str, list[tuple[Decimal, date]]] = defaultdict(list)
    for row in mrp["plan"]:
        claims[row["product"]].append((Decimal(str(row["qty"])), date.fromisoformat(str(row["need_by"]))))

    answer: dict[str, dict[str, str]] = {}
    for level in sorted({facts_of["level"] for facts_of in facts.values()}):
        for code in sorted(code for code in claims if facts[code]["level"] == level):
            facts_of = facts[code]
            gross = sum((qty for qty, _ in claims[code]), Decimal(0)).quantize(QTY)
            need_date = min(day for _, day in claims[code])
            keep = safety.get(code, Decimal(0))
            on_hand = usable.get(code, Decimal(0)) - _set_aside(profile, code, usable.get(code, Decimal(0)), keep)
            incoming = sum(
                (qty for day, qty in promised.get(code, []) if day <= need_date),
                Decimal(0),
            ).quantize(QTY)
            net = max(Decimal(0), gross + keep - on_hand - incoming).quantize(QTY)
            if net <= 0:
                planned = Decimal(0)
            elif facts_of["batch"] > 0:
                good = (facts_of["batch"] * facts_of["yield_pct"] / 100).quantize(QTY)
                wanted = max(net, facts_of["lot"])
                planned = ((wanted / good).to_integral_value(rounding=ROUND_CEILING) * good).quantize(QTY)
            else:
                planned = max(net, facts_of["lot"]).quantize(QTY)
            order_by = _days_before(need_date, facts_of["lead"], calendar)
            started = (
                (planned / (facts_of["batch"] * facts_of["yield_pct"] / 100)).to_integral_value(rounding=ROUND_CEILING)
                if facts_of["batch"] > 0
                else planned
            )
            answer[code] = {
                "item_code": code,
                "level": str(facts_of["level"]),
                "make_or_buy": facts_of["make_or_buy"],
                "need_date": _day(need_date),
                "gross": _q(gross),
                "on_hand": _q(on_hand),
                "incoming": _q(incoming),
                "safety": _q(keep),
                "net": _q(net),
                "planned_qty": _q(planned),
                "order_by": _day(order_by),
                "uom": facts_of["uom"],
            }
            if facts_of["make_or_buy"] == "make" and planned > 0:
                for component, qty_per, scrap in children[code]:
                    claims[component].append(
                        (
                            started * qty_per * (Decimal(1) + scrap / Decimal(100)),
                            order_by,
                        )
                    )
    return [answer[code] for code in sorted(answer, key=lambda c: (facts[c]["level"], c))]


# ---- checks ----------------------------------------------------------------------------------


def problems(out: Path, profile: Any) -> list[str]:
    """What is wrong with the ERP files, in plain words: they must hang together and agree with the worked answer."""
    folder = out / "erp"
    missing = [name for name in FILES if not (folder / f"{name}.csv").is_file()]
    if missing:
        return [f"erp/{name}.csv is not there" for name in missing]
    t = {name: read(folder / f"{name}.csv") for name in FILES}
    found: list[str] = []
    calendar = _calendar(profile)
    for name, header in FILES.items():
        # a file with no rows is a file with no data (`bom.csv` of a company that buys everything), and still has to
        # carry the contract's header
        first = (folder / f"{name}.csv").read_text(encoding="utf-8").splitlines()[:1]
        # the unit of a stock row is optional: files written before it was added still have the three-column header
        accepted = (header, header[:-1]) if name == "stock_on_hand" else (header,)
        if not first or [cell.strip() for cell in first[0].split(",")] not in accepted:
            found.append(f"erp/{name}.csv does not have the contract's header")
    known = {row["code"] for row in t["items"]}
    facts = _facts(profile)
    level = {row["code"]: int(row["low_level_code"]) for row in t["items"]}
    made = {row["code"]: row["make_or_buy"] for row in t["items"]}
    unit = {row["code"]: row["base_uom"] for row in t["items"]}
    billed = {row["parent_item_code"] for row in t["bom"]}
    for row in t["bom"]:
        for what in ("parent_item_code", "component_item_code"):
            if row[what] not in known:
                found.append(f"erp/bom.csv: {row[what]} is not in the item master")
        if level.get(row["parent_item_code"], 0) >= level.get(row["component_item_code"], 0):
            found.append(f"erp/bom.csv: {row['component_item_code']} is not below {row['parent_item_code']}")
        if made.get(row["parent_item_code"]) != "make":
            found.append(f"erp/bom.csv: {row['parent_item_code']} is bought but has a bill of materials")
        if row["uom"] != unit.get(row["component_item_code"]):
            found.append(f"erp/bom.csv: {row['component_item_code']} is in {row['uom']}, not its own unit")
        parent_facts = facts.get(row["parent_item_code"], {})
        want_type = "formula" if parent_facts.get("batch", Decimal(0)) > 0 else "assembly"
        if row["bom_type"] != want_type:
            found.append(f"erp/bom.csv: {row['parent_item_code']} is sent as {row['bom_type']}, not {want_type}")
        if want_type == "formula" and row["batch_qty"] != _q(parent_facts["batch"]):
            found.append(f"erp/bom.csv: {row['parent_item_code']} batch {row['batch_qty']} is not its planning batch")
        if want_type == "assembly" and row["batch_qty"]:
            found.append(f"erp/bom.csv: {row['parent_item_code']} is an assembly bill with a batch quantity")
        if not Decimal(0) < Decimal(row["yield_pct"]) <= 100:
            found.append(f"erp/bom.csv: {row['parent_item_code']} has a yield outside 0 to 100")
        if Decimal(row["qty_per"]) <= 0 or not Decimal(0) <= Decimal(row["scrap_pct"]) < 100:
            found.append(f"erp/bom.csv: {row['parent_item_code']} line {row['line_no']} has no quantity or bad scrap")
    planted = {(str(r["item_code"]), str(r["qty"]), str(r["uom"])) for r in _demo_refusals(profile)}
    seen_refusals = set()
    for row in t["stock_on_hand"]:
        key = (row["item_code"], row["qty"], row.get("uom", ""))
        if key in planted:  # a row the demo plants for the platform to refuse: not stock for the oracle
            seen_refusals.add(key)
            continue
        if row["item_code"] not in known or Decimal(row["qty"]) <= 0:
            found.append(f"erp/stock_on_hand.csv: {row['item_code']} {row['qty']} is not usable stock of an item")
    for key in sorted(planted - seen_refusals):
        found.append(f"erp/stock_on_hand.csv: the planted refusal {key} is missing")
    for row in t["open_pos"]:
        if row["item_code"] not in known or row["status"] != "acknowledged":
            found.append(f"erp/open_pos.csv: {row['po_no']} is not an acknowledged order for an item of the plan")
        if Decimal(row["qty"]) <= 0 or not row["promised_date"]:
            found.append(f"erp/open_pos.csv: {row['po_no']} has no quantity or no promised date")
    for row in t["production_plan"]:
        product = row["product_code"]
        if product not in known:
            found.append(f"erp/production_plan.csv: {product} is not an item of the plan")
        elif made.get(product) == "make" and product not in billed:
            found.append(f"erp/production_plan.csv: {product} is made but has no bill of materials")
        elif made.get(product) == "buy" and product in billed:
            found.append(f"erp/production_plan.csv: {product} is bought but has a bill of materials")
        if Decimal(row["qty"]) <= 0:
            found.append(f"erp/production_plan.csv: {row['order_no']} has no quantity")
    worked = _answer(profile)
    if t["mrp_expected"] != worked:
        found.append("erp/mrp_expected.csv is not the worked answer of the bills, the stock and the plan")
    for row in t["mrp_expected"]:
        if row["order_by"] > row["need_date"]:
            found.append(f"erp/mrp_expected.csv: {row['item_code']} is ordered after it is needed")
        if not calendar.is_working(date.fromisoformat(row["order_by"])):
            found.append(f"erp/mrp_expected.csv: {row['item_code']} is ordered on a day the plant is closed")
        if row["level"] != str(level.get(row["item_code"], -1)):
            found.append(f"erp/mrp_expected.csv: {row['item_code']} is at the wrong level")
    return found
