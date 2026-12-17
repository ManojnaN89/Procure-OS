"""The replay dataset of Autopilot step 2 (planning/specs/autopilot-step2-replay-spec.md, section 2).

    python -I datagen/generator/company_profile.py apex --replay      # -> data/datasets/apex-replay-v1
    python -I datagen/generator/company_profile.py --check data/datasets/apex-replay-v1

The company is the profile's, changed by its `replay:` section: a shorter history (start to cutoff) that ends at the
profile's stock, simulated by history.py like any other, then the window the replay plays day by day (replay/): the
ERP's daily exports, the store's issues, the requests people type in, how each supplier quotes, confirms and delivers,
the master changes of a day, the people script, every number both sides use (policy.csv, policy-alt.csv) and the
planted cases with the answer the plan gives (planted.csv). Everything comes from the profile and the seed, so two
runs write the same bytes; manifest.json carries their hash.

The generator never imports the platform. Money and quantities are Decimal (rule 1).
"""

import copy
import hashlib
import json
import re
import shutil
import tempfile
from collections import defaultdict
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from fractions import Fraction
from pathlib import Path
from typing import Any

import close_data
from common import Calendar, add_months, budget_last_month, daterange, dt_at, fy4, iso, month_start, sub_rng
from history import History, simulate
from history_close import Closing
from history_close import write as write_tables
from history_money import Money
from history_plan import production_lines
from master_files import read, write_csv
from stock_scenarios import HELD

PAISA4, QTY = Decimal("0.0001"), Decimal("0.001")
WHOLE_UNITS = {"NOS", "OTH"}  # counted in whole units; every other unit has three decimals
# the ERP's files, in the column order of the templates of backend/p2p/requests/demand_files.py
ERP_FILES = {
    "production_order": "order_no,product_code,qty,need_by,reason,location_code,status",
    "production_order_line": "order_no,item_code,qty,unit,need_by,status",
    "sales_order": "order_no,customer,product_code,qty,need_date",
    "demand_plan": "plan_no,product_code,qty,period,status",
    "mrp_result": "plan_no,line_no,item_code,qty,unit,need_by,location_code,basis,status",
    "erp_pr": "pr_no,line_no,item_code,qty,unit,need_by,location_code,department_code,basis,status",
}
PURCHASE_DEMAND = ("production_order_line", "mrp_result", "erp_pr")  # the files that ask for something to be bought
REPLAY_FILES = {
    "erp_export": "day,arrives_at",
    "stock_issue": "date,item_code,seq,location_code,qty,purpose,ref",
    "manual_request": "ref,date,requester,item_code,qty,need_by,location_code,cost_centre_code,note,planted,priority",
    "quote_book": "supplier_code,item_code,valid_from,valid_to,replies,reply_after_days,unit_price,lead_days,valid_days",
    "performance": "supplier_code,item_code,week_start,ack_after_days,answer,date_change_days,delivery_offset_days,"
    "first_lot_pct,second_lot_after_days,reject_pct,reject_reason",
    "open_po_arrival": "po_no,po_line_no,arrive_on,qty_received,qty_rejected,reject_reason",
    "events": "date,seq,kind,payload",
    "people": "stop_code,role,action,after_working_days,reason_text",
    "policy": "key,value,source",
    "policy-alt": "key,value,source",
    "planted": "id,kind,date,refs,expected,note",
}
HASH_METHOD = (
    "sha256 over every file but manifest.json in sorted relative path order: the path, a NUL, the bytes, a NUL"
)
IST = "+05:30"
MAINTENANCE_NOTES = (
    "Needed after a breakdown on the CNC lathe",
    "Spare for the planned maintenance shutdown",
    "Replacement for a worn part found in the weekly check",
    "Asked for by the maintenance foreman",
)
SERVICE_NOTE = "Extra calibration of the test bench after a motor change"


# ---- small helpers ----------------------------------------------------------------------------------------------------


def q4(x: Decimal) -> Decimal:
    return x.quantize(PAISA4)


def qty_text(qty: Decimal, unit: str) -> str:
    """NOS (and OTH) in whole units; KGS, LTR and MTR with three decimals."""
    return f"{qty.quantize(Decimal(1))}" if unit in WHOLE_UNITS else f"{qty.quantize(QTY)}"


def day_of(text: str) -> date:
    return date.fromisoformat(text)


def at(day: date, hhmm: str) -> str:
    return f"{day.isoformat()}T{hhmm}:00{IST}"


def case_key(kind: str, doc: str, line: int | str = 1) -> str:
    """The case key of spec 7.3: <source_kind>:<doc>:<line>."""
    return f"{kind}:{doc}:{line}"


def dataset_hash(out: Path) -> str:
    """The hash manifest.json carries (HASH_METHOD)."""
    h = hashlib.sha256()
    for path in sorted((p for p in out.rglob("*") if p.is_file()), key=lambda p: p.relative_to(out).as_posix()):
        rel = path.relative_to(out).as_posix()
        if rel == "manifest.json":
            continue
        h.update(rel.encode() + b"\0")
        h.update(path.read_bytes())
        h.update(b"\0")
    return h.hexdigest()


def po_total(qty: Decimal, price: Decimal, rate: Decimal, intra: bool) -> tuple[Decimal, Decimal, Decimal, Decimal]:
    """A one-line PO: taxable half-up to paise, then each GST head half-up (CGST and SGST within the state, else IGST),
    and the total with GST: (taxable, CGST, SGST, IGST) summed as the platform's order does."""
    cent = Decimal("0.01")
    taxable = (qty * price).quantize(cent, ROUND_HALF_UP)
    half = (taxable * rate / 200).quantize(cent, ROUND_HALF_UP) if intra else Decimal(0)
    igst = Decimal(0) if intra else (taxable * rate / 100).quantize(cent, ROUND_HALF_UP)
    return taxable, half, igst, taxable + 2 * half + igst


def write_rows(path: Path, header: str, rows: list[dict[str, Any]]) -> int:
    write_csv(path, header.split(","), rows)
    return len(rows)


# ---- the company for the replay ---------------------------------------------------------------------------------------


def replay_profile(profile: Any) -> Any:
    """The profile with its `replay:` section applied: the shorter history, the planted items and contract, the stock at
    the cutoff. The profile itself is left as it is (apex-v1 never sees the change)."""
    r = profile["replay"]
    data = copy.deepcopy(profile.data)
    data.pop("replay")
    for key in ("mrp", "mrp_runs", "cutover"):  # the ERP→MRP demo and the go-live files are not part of the replay
        data.pop(key, None)
    h = data["history"]
    h.update(start=r["start"], cutoff=r["cutoff"], seed=r["seed"])
    for key, value in r["history"].items():
        (h["production"] if key == "last_start" else h)[key] = copy.deepcopy(value)
    data.update(dataset=r["dataset"], description=r["description"], price_list_dates=list(r["price_list_dates"]))
    data["opening_stock_date"] = r["start"]
    data["budgets"]["locks"]["through"] = r["locks_through"]
    for item in data["items"]:
        if item["code"] in r["on_hand"]:
            item["on_hand"] = r["on_hand"][item["code"]]
    data["items"] += copy.deepcopy(r["items"]) + copy.deepcopy(r["more_items"])
    data["contracts"] += copy.deepcopy(r["contracts"])
    data["categories"] += copy.deepcopy(r["categories"])
    data["suppliers"] += copy.deepcopy(r["suppliers"])
    data["price_records"] += copy.deepcopy(r["price_records"])
    h["cost_centre"].update(r["cost_centre"])
    h["suppliers"].update(copy.deepcopy(r["behaviour"]))
    data["inputs"]["product"]["rows"] += copy.deepcopy(r["products"])
    data["inputs"]["bom"]["rows"] += copy.deepcopy(r["bom"])
    derived = copy.copy(profile)
    derived.data = data
    derived.replay = r
    return derived


def plant_master(r: dict[str, Any], out: Path) -> None:
    """The master change of a planted case that the profile's own rows cannot say: P-DOC-1's document expiry."""
    doc = r["planted"]["documents"]
    path = out / "master" / "supplier_document.csv"
    with path.open(encoding="utf-8") as f:
        header = f.readline().strip()
    rows = read(path)
    for row in rows:
        if (row["supplier_code"], row["doc_type"]) == (doc["supplier"], doc["doc_type"]):
            row["expires_on"] = doc["expires"]
    write_rows(path, header, rows)


# ---- orders planted in the history ------------------------------------------------------------------------------------


def last_paid(
    po: list[dict[str, Any]], po_line: list[dict[str, Any]], item: str, before: str = "9999"
) -> Decimal | None:
    """The unit price of the latest order line of an item created before a day (cancelled orders do not count)."""
    head = {p["no"]: p for p in po if p.get("status") != "cancelled"}
    lines = [
        (head[ln["po_no"]]["created_at"], ln["po_no"], Decimal(ln["unit_price"]))
        for ln in po_line
        if ln["item_code"] == item and ln["po_no"] in head and head[ln["po_no"]]["created_at"][:10] < before
    ]
    return max(lines)[2] if lines else None


def plant_order(hist: History, spec: dict[str, Any]) -> dict[str, Any]:
    """One order of the history made by the simulation's own steps (requisition, approval, order, confirmation and
    delivery) at a set price. Unless it stays open, what arrives is taken into stock and used the same day, so the
    history still ends at the profile's stock."""
    day = hist.working(day_of(spec["day"]))
    item, qty, price = spec["item"], Decimal(spec["qty"]), Decimal(spec["price"])
    req = hist.requisition(dt_at(day, 10), [(item, qty)], f"Spares: {hist.items[item]['name'].lower()}")
    need = next(n for n in hist.waiting if n.request_no == req)
    hist.waiting.remove(need)
    before = {d: len(v) for d, v in hist.accept.items()}
    habit = hist.behaviour[spec["supplier"]]
    if "late" in spec:  # a planted record: exactly on time or exactly late, whole, no date change
        hist.behaviour[spec["supplier"]] = {
            **habit,
            "on_time": 0.0 if spec["late"] else 1.0,
            "part": 0.0,
            "date_change": 0.0,
        }
    hist.order(max(need.approved, dt_at(day, 11)), spec["supplier"], [need], "single_source", price=price)
    hist.behaviour[spec["supplier"]] = habit
    po, line = hist.tables["po"][-1], hist.tables["po_line"][-1]
    line["unit_price"] = f"{price:.4f}"  # four places: the simulation writes rupees and paise
    for d in sorted(hist.accept):
        for got_item, got, cost, ref, _use in hist.accept[d][before.get(d, 0) :]:
            hist.move(d, got_item, "receipt", got, cost, "", ref)
            hist.move(d, got_item, "issue", got, cost, hist.cost_centre(got_item), "")
        hist.accept[d] = hist.accept[d][: before.get(d, 0)]
    request = next(r for r in hist.tables["request"] if r["no"] == req)
    return {"po": po, "line": line, "request": request}


def plant_history(hist: History, r: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """The past orders the planted cases need, and P-LIM-3's guard: the last price paid for its item is at least the
    figure that keeps all its quotes within the price check (an order is planted only when the history's is lower)."""
    placed = {spec["for"]: plant_order(hist, spec) for spec in r["past_orders"]}
    placed |= {spec["for"]: plant_order(hist, {**spec, "late": False}) for spec in r["edge_orders"]}
    for s in r["series"]:  # a planted supplier's whole record, so its on-time share is exact
        day = hist.working(day_of(s["from"]))
        for n in range(s["count"]):
            plant_order(hist, {**s, "day": iso(day), "late": n % s["late_every"] == 0})
            day = hist.plus(day, s["every"])
    guard = r["guard_order"]
    price = last_paid(hist.tables["po"], hist.tables["po_line"], guard["item"])
    if price is None or price < Decimal(guard["at_least"]):
        created = {p["no"]: p["created_at"][:10] for p in hist.tables["po"]}
        days = [created[ln["po_no"]] for ln in hist.tables["po_line"] if ln["item_code"] == guard["item"]]
        day = hist.plus(day_of(max(days)), 1) if days else hist.start
        placed[guard["for"]] = plant_order(hist, {**guard, "day": iso(day), "qty": "10"})
    return placed


def write_history(rp: Any, out: Path) -> tuple[dict[str, int], dict[str, dict[str, Any]]]:
    hist = simulate(rp, out)
    books = Money(hist).run()
    placed = plant_history(hist, rp.replay)
    tables = Closing(hist, books).run()
    prices = {it["code"]: it["price"] for it in rp["items"]}
    counts = write_tables(out, tables, hist.opening, hist.start, hist.loc, prices)
    close_data.gstr2b(rp, out)  # the GSTR-2B files of the history's months, as every history has
    held = [
        dict(zip(HELD[:-1] if len(row) == len(HELD) - 1 else HELD, map(str, row), strict=True))
        for row in rp.replay["held"]
    ]
    write_csv(out / "history" / "stock_held.csv", HELD, held)  # held stock at the cutoff (P-STK-5), not on hand
    counts["history/stock_held"] = len(held)
    return counts, placed


def write_inputs(rp: Any, out: Path) -> dict[str, int]:
    """inputs/: only the products and the bill of materials; the window's demand is in replay/erp/."""
    counts = {}
    for name in ("product", "bom"):
        t = rp["inputs"][name]
        rows = [dict(zip(t["columns"], (str(v) for v in row), strict=True)) for row in t["rows"]]
        write_csv(out / "inputs" / f"{name}.csv", t["columns"], rows)
        counts[name] = len(rows)
    return counts


# ---- the window -------------------------------------------------------------------------------------------------------


class Window:
    """Everything the replay feeds day by day (replay/), worked out from the profile, the seed and the history."""

    def __init__(self, rp: Any, out: Path, placed: dict[str, dict[str, Any]]) -> None:
        self.rp, self.r, self.out, self.placed = rp, rp.replay, out, placed
        self.seed = self.r["seed"]
        self.m = {p.stem: read(p) for p in (out / "master").glob("*.csv")}
        self.hist = {name: read(out / "history" / f"{name}.csv") for name in ("po", "po_line", "request_line")}
        self.cal = Calendar(self.m["location"])
        self.loc = self.m["location"][0]["code"]
        self.first, self.last = (day_of(d) for d in self.r["window"])
        self.items = {r["code"]: r for r in self.m["item"]}
        self.plan = {r["item_code"]: r for r in self.m["item_location"]}
        self.on_hand = {str(it["code"]): Decimal(str(it["on_hand"])) for it in rp["items"] if "on_hand" in it}
        self.cc_of = {str(k): str(v) for k, v in rp["history"]["cost_centre"].items()}
        self.behaviour = rp["history"]["suppliers"]
        self.policy = {k: v for k, v, _ in self.r["policy"]}
        self.p = self.r["planted"]
        self.bom = [dict(zip(self.rp["inputs"]["bom"]["columns"], (str(v) for v in row), strict=True))
                    for row in self.rp["inputs"]["bom"]["rows"]]  # fmt: skip
        self.exports: dict[date, dict[str, list[dict[str, str]]]] = defaultdict(lambda: defaultdict(list))
        self.prs: list[dict[str, Any]] = []  # the ERP's requisition documents: day, lines, case
        self.manual: list[dict[str, Any]] = []
        self.planted: list[dict[str, str]] = []
        self.arrivals: list[dict[str, str]] = []
        self.resend: date | None = None
        self.quiet = self._quiet_days()

    # -- calendar --

    def working(self, d: date) -> bool:
        return self.cal.is_working(d, self.loc)

    def plus(self, d: date, n: int) -> date:
        return self.cal.add_working(d, n, self.loc)

    def cap_days(self) -> list[date]:
        return [day_of(self.p["cap_1"]["date"]), day_of(self.p["cap_2"]["date"])]

    def _quiet_days(self) -> set[date]:
        """The days before each daily-cap day on which nothing new may arrive (P-CAP-1 and P-CAP-2)."""
        days: set[date] = set()
        for cap in self.cap_days():
            days |= set(daterange(self.plus(cap, -int(self.r["quiet_working_days"])), cap - timedelta(days=1)))
        return days

    def cut_days(self) -> set[date]:
        cut = self.p["budget"]
        return set(daterange(day_of(cut["cut"]), day_of(cut["restore"]) - timedelta(days=1)))

    def open_days(self) -> list[date]:
        """Working days of the window on which unplanned requisitions and requests may arrive."""
        planted = {self.resend} if self.resend else set()
        closed = self.quiet | self.cut_days() | set(self.cap_days()) | planted
        return [d for d in daterange(self.first, self.last) if self.working(d) and d not in closed]

    # -- the item master --

    def unit(self, item: str) -> str:
        return self.items[item]["base_uom"]

    def qty(self, item: str, qty: Decimal) -> str:
        return qty_text(qty, self.unit(item))

    def cost_centre(self, item: str) -> str:
        return self.cc_of.get(item) or self.cc_of[self.items[item]["category_code"]]

    def department(self, item: str) -> str:
        return next(c["department_code"] for c in self.m["cost_centre"] if c["code"] == self.cost_centre(item))

    def need_by(self, item: str, day: date) -> date:
        return self.plus(day, int(self.items[item]["default_lead_days"]) + 5)

    def draw_qty(self, R: Any, item: str) -> Decimal:
        return Decimal(R.randint(5, 20)) if self.unit(item) not in WHOLE_UNITS else Decimal(R.randint(1, 4))

    # -- the builds: production orders and the ERP's MRP ------------------------------------------------------------

    def builds(self) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """Sales-driven builds as production orders released before their start, plan-driven ones for the months the
        ERP's MRP runs in the window. Drawn again until the number of sales-driven ones is in its range."""
        cfg, prod = self.rp["history"]["production"], self.r["production"]
        low, high = prod["sales_orders"]
        for attempt in range(200):
            R = sub_rng(self.seed, f"builds:{attempt}")
            sales, plans = [], []
            month = month_start(self.first)
            while month <= add_months(month_start(self.last), 1):
                for product, (lo, hi) in sorted(prod["orders_per_month"].items()):
                    for _ in range(R.randint(lo, hi)):
                        start = self.cal.next_working(month + timedelta(days=R.randint(2, 26)), self.loc)
                        build = {"product": product, "qty": R.randint(*cfg["qty"][product]) // 5 * 5, "start": start}
                        if R.bern(cfg["sales_share"]):
                            release = self._release(start, R.randint(*cfg["release_days"]))
                            customer, need = R.choice(cfg["customers"]), self.plus(start, R.randint(5, 10))
                            if release:
                                sales.append({**build, "release": release, "customer": customer, "need_date": need})
                        elif start.month == month.month and month > month_start(self.first):
                            plans.append(build)
                month = add_months(month, 1)
            if low <= len(sales) <= high:
                return sorted(sales, key=lambda b: (b["release"], b["start"], b["product"])), plans
        raise RuntimeError("no draw of the window's builds gives the planned number of sales orders")

    def _release(self, start: date, days: int) -> date | None:
        """The day the ERP releases a production order: so many working days before its start, earlier when that day
        is quiet; None when it falls outside the window."""
        release = self.plus(start, -days)
        # a planted requisition of a material is the only demand for it on its day, so no line is combined with it
        alone = {day_of(self.p[k]["date"]) for k in ("lim_1", "lim_2", "lim_3", "lim_3b")}
        while release >= self.first and (release in self.quiet | alone or not self.working(release)):
            release -= timedelta(days=1)
        return release if self.first <= release <= self.last else None

    def production(self) -> None:
        sales, plans = self.builds()
        for k, b in enumerate(sales, 1):
            no, so = f"PRO-CKN-{fy4(b['start'])}-{300 + k:05d}", f"SO-{3000 + k}"
            order = {"order_no": no, "product_code": b["product"], "qty": str(b["qty"]), "need_by": iso(b["start"]),
                     "reason": so, "location_code": self.loc, "status": ""}  # fmt: skip
            day = self.exports[b["release"]]
            day["sales_order"].append({"order_no": so, "customer": b["customer"], "product_code": b["product"],
                                       "qty": str(b["qty"]), "need_date": iso(b["need_date"])})  # fmt: skip
            day["production_order"].append(order)
            day["production_order_line"] += [{**ln, "status": ""} for ln in production_lines(self.bom, [order])]
        by_month: dict[date, list[dict[str, Any]]] = defaultdict(list)
        for b in plans:
            by_month[month_start(b["start"])].append(b)
        for month, builds in sorted(by_month.items()):
            self.mrp(month, builds)

    def mrp(self, month: date, builds: list[dict[str, Any]]) -> None:
        """The demand plan of a month's plan-driven builds (sent on plan_day of the month before) and the ERP's gross
        MRP for them (on mrp_day): one line per material, the bill of materials times the plan, needed by the first
        build that uses it."""
        prod, before = self.r["production"], add_months(month, -1)
        totals: dict[str, int] = defaultdict(int)
        for b in builds:
            totals[b["product"]] += b["qty"]
        self.exports[before.replace(day=prod["plan_day"])]["demand_plan"] += [
            {"plan_no": f"DP-{month:%Y-%m}", "product_code": p, "qty": str(q), "period": f"{month:%Y-%m}",
             "status": "approved"}
            for p, q in sorted(totals.items())
        ]  # fmt: skip
        need: dict[str, tuple[Decimal, date]] = {}
        for b in builds:
            for row in (r for r in self.bom if r["product_code"] == b["product"]):
                qty, when = need.get(row["item_code"], (Decimal(0), b["start"]))
                need[row["item_code"]] = (qty + Decimal(row["qty"]) * b["qty"], min(when, b["start"]))
        self.exports[before.replace(day=prod["mrp_day"])]["mrp_result"] += [
            {"plan_no": f"MRP-{month:%Y-%m}", "line_no": str(n), "item_code": item, "qty": self.qty(item, qty),
             "unit": self.unit(item), "need_by": iso(when), "location_code": self.loc, "basis": "gross", "status": ""}
            for n, (item, (qty, when)) in enumerate(sorted(need.items()), 1)
        ]  # fmt: skip

    # -- requisitions and requests ----------------------------------------------------------------------------------

    def pr(self, day: date, lines: list[tuple[str, Decimal]], case: str = "") -> dict[str, Any]:
        doc: dict[str, Any] = {"day": day, "lines": lines, "case": case, "no": ""}
        self.prs.append(doc)
        return doc

    def requests(self) -> None:
        """The ERP's own requisitions and the requests people type in besides the planted ones: the calibrations of the
        window's service months and spares, never two for one item within the duplicate window (P-DUP-1 is planted)."""
        R = sub_rng(self.seed, "requests")
        months = [add_months(month_start(self.first), n) for n in range(3)]
        planted = len(self.prs)
        for s in self.rp["history"].get("services", []):
            for month in months:
                if s["months"] == "all" or f"{month:%Y-%m}" in s["months"]:
                    day = self.cal.next_working(month + timedelta(days=s.get("day", 1) - 1), self.loc)
                    self.pr(day, [(s["item"], Decimal(str(s.get("qty", 1))))])
        spacing = int(self.policy["duplicate_window_days"]) + 1
        taken: dict[str, list[date]] = defaultdict(list)
        for doc in self.prs:
            for item, _ in doc["lines"]:
                taken[item].append(doc["day"])
        for m in self.manual:
            taken[m["item"]].append(m["day"])
        days, pool = self.open_days(), list(self.r["maintenance_items"])
        # a price case's item is not bought in the window before it, so its last price paid is the planted one
        after = {self.p[k]["item"]: day_of(self.p[k]["date"]) for k in ("price_1", "price_2")}

        def place(items: list[str]) -> tuple[str, date]:
            for _ in range(500):
                item, d = R.choice(items), R.choice(days)
                if d > after.get(item, d - timedelta(days=1)) and all(
                    abs((d - t).days) >= spacing for t in taken[item]
                ):
                    taken[item].append(d)
                    return item, d
            raise RuntimeError("no room left in the window for another request: add maintenance items")

        for _ in range(R.randint(*self.r["erp_pr_lines"]) - (len(self.prs) - planted)):
            item, d = place(pool)
            self.pr(d, [(item, self.draw_qty(R, item))])
        for _ in range(int(self.r["manual_requests"])):
            item, d = place([*pool, "SV-01"])
            service = self.items[item]["kind"] == "service"
            self.manual.append({"day": d, "requester": R.choice(["U01", "U11", "U12"]), "item": item,
                                "qty": Decimal(1) if service else self.draw_qty(R, item),
                                "note": SERVICE_NOTE if service else R.choice(MAINTENANCE_NOTES), "planted": "", "case": ""})  # fmt: skip

    def number_requisitions(self) -> None:
        """PR numbers in the order the ERP raised them, and each document's rows on its day's export."""
        self.prs.sort(key=lambda d: (d["day"], d["case"] == "", d["case"]))
        for n, doc in enumerate(self.prs, 5001):
            doc["no"] = f"PR-{n}"
            for k, (item, qty) in enumerate(doc["lines"], 1):
                self.exports[doc["day"]]["erp_pr"].append(
                    {"pr_no": doc["no"], "line_no": str(k), "item_code": item, "qty": self.qty(item, qty),
                     "unit": self.unit(item), "need_by": iso(self.need_by(item, doc["day"])), "location_code": self.loc,
                     "department_code": self.department(item), "basis": "net", "status": ""}  # the ERP netted it (spec 3 rule 2)
                )  # fmt: skip
        self.manual.sort(key=lambda m: (m["day"], m["case"] == "", m["case"]))
        for n, m in enumerate(self.manual, 1):
            m["ref"] = f"MAN-{n:03d}"

    # -- the planted cases ------------------------------------------------------------------------------------------

    def plant(self, pid: str, kind: str, day: date, refs: list[str], expected: str, note: str) -> None:
        self.planted.append({"id": pid, "kind": kind, "date": iso(day), "refs": ";".join(refs), "expected": expected,
                             "note": note})  # fmt: skip

    def planted_requisitions(self) -> None:
        """The planted cases that arrive as the ERP's requisitions (refs are filled once the documents are numbered)."""
        p = self.p
        self.dup = [self.pr(day_of(d), [(p["dup"]["item"], Decimal(q))], "P-DUP-1") for d, q in zip(p["dup"]["dates"], p["dup"]["qty"], strict=True)]  # fmt: skip
        self.quote = self.pr(
            day_of(p["quote"]["date"]), [(p["quote"]["item"], Decimal(p["quote"]["qty"]))], "P-QUOTE-1"
        )
        for key in ("lim_1", "lim_2"):
            c = p[key]
            setattr(self, key, self.pr(day_of(c["date"]), [(i, Decimal(q)) for i, q in c["lines"]], c["id"]))
        for key in ("price_1", "price_2", "lim_3", "lim_3b", "budget"):
            c = p[key]
            setattr(self, key, self.pr(day_of(c["date"]), [(c["item"], Decimal(c["qty"]))], c["id"]))
        cap1, cap2 = p["cap_1"], p["cap_2"]
        self.cap_1 = [self.pr(day_of(cap1["date"]), [(i, Decimal(cap1["qty"]))], f"P-CAP-1:{n:02d}")
                      for n, i in enumerate(cap1["items"], 1)]  # fmt: skip
        price = self.contract_prices()
        self.cap_2 = [self.pr(day_of(cap2["date"]), [(i, Decimal(cap2["value"]) / price[i])], f"P-CAP-2:{n:02d}")
                      for n, i in enumerate(cap2["items"], 1)]  # fmt: skip

    def planted_manual(self) -> None:
        for pid, kind, day, requester, item, qty in self.p["manual"]:
            when = day_of(day) if day else self.already_ordered_day()
            self.manual.append({"day": when, "requester": requester, "item": item, "qty": Decimal(qty),
                                "note": MANUAL_NOTES[kind], "planted": kind, "case": pid})  # fmt: skip

    def planted_edges(self) -> None:
        """The E-RP1-4 edge cases: kit production orders netted against stock, one requisition per route and tier case,
        the emergency typed in by a person (its rows' refs are filled once numbered)."""
        p = self.p
        self.stock_orders: dict[str, list[dict[str, str]]] = {}
        for n, (pid, kit, release, orders) in enumerate(p["stock"], 1):
            mine = []
            for k, (need_by, qty) in enumerate(orders, 1):
                no, so = f"MO-{day_of(need_by):%y%m}-{900 + 10 * n + k}", f"SO-{3900 + 10 * n + k}"
                order = {"order_no": no, "product_code": kit, "qty": qty, "need_by": need_by, "reason": so,
                         "location_code": self.loc, "status": ""}  # fmt: skip
                day = self.exports[day_of(release)]
                day["sales_order"].append({"order_no": so, "customer": "Vidarbha Irrigation Traders", "product_code": kit,
                                           "qty": qty, "need_date": iso(self.plus(day_of(need_by), 5))})  # fmt: skip
                day["production_order"].append(order)
                day["production_order_line"] += [{**ln, "status": ""} for ln in production_lines(self.bom, [order])]
                mine.append(order)
            self.stock_orders[pid] = mine
        self.edge_prs: dict[str, dict[str, Any]] = {}
        cases = [(c["id"], c["date"], c["item"], c["qty"]) for c in (p["single"], p["tie"])]
        cases += [(pid, d, item, qty) for pid, d, item, qty, _ in p["reorder_days"]]
        cases += [(pid, d, item, qty) for pid, d, item, qty, *_ in p["on_time"]]
        cases += [(pid, d, item, qty) for pid, d, item, qty, _, _ in p["tier"]]
        for pid, d, item, qty in cases:
            self.edge_prs[pid] = self.pr(day_of(d), [(item, Decimal(qty))], pid)
        e = p["emergency"]
        self.manual.append({"day": day_of(e["date"]), "requester": e["requester"], "item": e["item"], "qty": Decimal(e["qty"]),
                            "note": "Torque wrench broke during the pump assembly; the line is stopped", "planted": "emergency",
                            "case": e["id"], "priority": "urgent"})  # fmt: skip

    def edge_rows(self, keys: Any) -> None:
        p = self.p
        notes = {
            "P-STK-1": "free stock is exactly the need: no request",
            "P-STK-2": "one unit more than the free stock: a request for 1",
            "P-STK-3": "two shortfalls 7 days apart: one requisition line of 22",
            "P-STK-4": "two shortfalls 8 days apart: two requisition lines, 10 and 12",
            "P-STK-5": "the only stock is held in quarantine: it never covers, a request for 15",
            "P-STK-6": "the open order of the cutoff is due after the need: it never covers, a request for 30",
        }
        for pid, kit, _release, _orders in p["stock"]:
            orders = self.stock_orders[pid]
            item = next(b["item_code"] for b in self.bom if b["product_code"] == kit)
            self.plant(
                pid,
                "stock",
                day_of(_release),
                [case_key("production_order", o["order_no"], item) for o in orders],
                "go",
                notes[pid],
            )
        for (pid, item), what in zip(p["reorder"], ("at the reorder point on day one: a reorder request for 20 (up to 30)",
                                                    "one unit above the reorder point: no reorder"), strict=True):  # fmt: skip
            self.plant(pid, "stock", self.first, [f"reorder:{item}:{iso(self.first)}"], "go", what)
        s = p["single"]
        self.plant(
            s["id"],
            "route",
            day_of(s["date"]),
            keys(self.edge_prs[s["id"]]),
            "go",
            f"route single_source: {s['item']} is marked single-source from {s['supplier']} (events.csv); under the agreement limit",
        )
        e = p["emergency"]
        ref = next(m["ref"] for m in self.manual if m["case"] == e["id"])
        self.plant(
            e["id"],
            "route",
            day_of(e["date"]),
            [case_key("manual", ref)],
            "go",
            f"route emergency (priority urgent): a direct buy from {e['supplier']}, the usual supplier; the Manager agrees",
        )
        for pid, d, item, _qty, days in p["reorder_days"]:
            route = (
                "reorder (safe reorder from SUP-012)"
                if days <= int(self.policy["reorder_within_days"])
                else "rfq (quotation)"
            )
            self.plant(
                pid,
                "route",
                day_of(d),
                keys(self.edge_prs[pid]),
                "go",
                f"the last order of {item} from SUP-012 was {days} days before: route {route}",
            )
        for pid, d, _item, _qty, supplier, good, total in p["on_time"]:
            share = Fraction(good, total) * 100
            route = (
                "reorder (safe reorder)" if share >= Fraction(self.policy["reorder_on_time_pct"]) else "rfq (quotation)"
            )
            self.plant(
                pid,
                "route",
                day_of(d),
                keys(self.edge_prs[pid]),
                "go",
                f"{supplier} delivered {good} of {total} on time ({float(share):.2f}%): route {route}",
            )
        t = p["tie"]
        self.plant(
            t["id"],
            "route",
            day_of(t["date"]),
            keys(self.edge_prs[t["id"]]),
            "go",
            f"two quotes of the same total cost; the earlier delivery wins: {t['winner']}",
        )
        approver = {"request": "the Manager (REQ-03)", "100000.00": "PO-01: the Buyer approves when eligible",
                    "100000.01": "PO-02: the Manager", "500000.00": "PO-02: the Manager",
                    "500000.01": "PO-02: the Manager"}  # fmt: skip
        for pid, d, item, qty, what, value in p["tier"]:
            if what == "request":
                self.plant(
                    pid,
                    "tier",
                    day_of(d),
                    keys(self.edge_prs[pid]),
                    "over_limit_request",
                    f"request of Rs {value} at the last price paid: {approver['request']}",
                )
            else:
                self.plant(
                    pid,
                    "tier",
                    day_of(d),
                    keys(self.edge_prs[pid]),
                    "over_limit_po",
                    f"PO total with GST of Rs {value} ({self.po_figures(item, qty, d)}): {approver[value]}, "
                    "after the request's own approval",
                )

    def po_figures(self, item: str, qty: str, day: str) -> str:
        """The tier PO's figures from the lowest quote in force on its requisition's day."""
        live = [r for r in self.r["quote_spans"] if r[1] == item and r[2] <= day <= r[3]]
        supplier, _, _, _, price, _ = min(live, key=lambda r: Decimal(r[4]))
        intra = (
            next(s["state_code"] for s in self.m["supplier"] if s["code"] == supplier)
            == self.m["location"][0]["state_code"]
        )
        taxable, half, igst, total = po_total(
            Decimal(qty), Decimal(price), Decimal(self.items[item]["gst_rate_after"]), intra
        )
        gst = f"CGST {half} + SGST {half}" if intra else f"IGST {igst}"
        return f"{supplier} {qty} x {price}: taxable {taxable} + {gst}"

    def open_order(self) -> dict[str, Any]:
        return self.placed["P-MAN-3"]["line"]

    def already_ordered_day(self) -> date:
        """P-MAN-3 is typed a week before the open order of its item is due, which is after the duplicate window."""
        due = day_of(self.open_order()["promised_date"])
        return self.cal.prev_working(due - timedelta(days=8), self.loc)

    def manual_need_by(self, m: dict[str, Any]) -> date:
        if m["planted"] == "already_ordered":
            return self.plus(day_of(self.open_order()["promised_date"]), 3)
        return self.plus(m["day"], 7)

    def contract_prices(self) -> dict[str, Decimal]:
        """Active contract prices by item (each item is on one contract)."""
        return {r["item_code"]: Decimal(r["price"]) for r in self.m["price_record"] if r["contract_code"] and r["status"] == "active"}  # fmt: skip

    def planted_rows(self) -> None:
        p, keys = self.p, lambda doc: [case_key("erp_pr", doc["no"], k) for k in range(1, len(doc["lines"]) + 1)]
        self.plant(
            "P-DUP-1",
            "duplicate",
            self.dup[1]["day"],
            keys(self.dup[0]) + keys(self.dup[1]),
            "duplicate",
            f"{p['dup']['item']} asked for again the next export day while the first requisition's line is open",
        )
        q = p["quote"]
        self.plant(
            "P-QUOTE-1",
            "quotes",
            self.quote["day"],
            keys(self.quote),
            "too_few_quotes",
            f"two quotes needed; {q['replies']} quotes, {q['silent']} stays silent",
        )
        self.plant(
            "P-LIM-1",
            "limit",
            self.lim_1["day"],
            keys(self.lim_1),
            "go",
            f"request of Rs {p['lim_1']['value']} at contract prices: approved by policy, PO by Autopilot",
        )
        self.plant(
            "P-LIM-2",
            "limit",
            self.lim_2["day"],
            keys(self.lim_2),
            "over_limit_request",
            f"request of Rs {p['lim_2']['value']} at the last price paid: the rule table, plant head U07",
        )
        for key, expected in (("price_1", "go"), ("price_2", "price_jump")):
            c = getattr(self, key)
            pct = (Fraction(p[key]["quote"]) / Fraction(self.placed[p[key]["id"]]["line"]["unit_price"]) - 1) * 100
            self.plant(
                p[key]["id"],
                "price",
                c["day"],
                keys(c),
                expected,
                f"quote {p[key]['quote']} is {float(pct):.2f}% above the last price paid",
            )
        for key, expected in (("lim_3", "go"), ("lim_3b", "over_limit_po")):
            c, low = getattr(self, key), min(Decimal(v) for v in p[key]["quotes"].values())
            self.plant(
                p[key]["id"],
                "limit",
                c["day"],
                keys(c),
                expected,
                f"lowest quote {low}: PO of Rs {p[key]['value']} before GST",
            )
        for docs, what in ((self.cap_1, "the count"), (self.cap_2, "the value")):
            pid = docs[0]["case"].split(":")[0]
            capped = self.capped(docs)
            self.plant(pid, "cap", docs[0]["day"], [k for d in docs for k in keys(d)], "daily_cap",
                       f"{len(docs) - len(capped)} go by Autopilot in request order; {', '.join(d['no'] for d in capped)} "
                       f"daily_cap ({what})")  # fmt: skip
        b = p["budget"]
        self.plant(
            "P-BUD-1",
            "budget",
            self.budget["day"],
            keys(self.budget),
            "no_budget",
            f"{b['cost_centre']}/{b['gl']} cut to Rs {b['cut_to']} a month from {b['months'][0]} to {b['months'][1]} on {b['cut']}",
        )
        d = p["documents"]
        self.plant("P-DOC-1", "documents", day_of(d["expires"]) + timedelta(days=1), [f"supplier:{d['supplier']}:{d['doc_type']}"],
                   "supplier_documents", f"{d['supplier']} not invited and no PO from {iso(day_of(d['expires']) + timedelta(days=1))} "
                   f"to {iso(day_of(d['renewed']) - timedelta(days=1))}; renewed {d['renewed']}")  # fmt: skip
        for key, expected in (("stale_1", "go"), ("stale_2", "stale_data")):
            s = p[key]
            sat = day_of(s["saturday"])
            mon = sat + timedelta(days=2)
            self.plant(
                s["id"],
                "stale",
                mon,
                [f"erp_export:{iso(sat)}", f"erp_export:{iso(mon)}"],
                expected,
                f"export Sat {s['sat_at']}, none Sun, Mon {s['monday_at']}",
            )
        assert self.resend is not None
        self.plant(
            "P-RESEND-1",
            "resend",
            self.resend,
            [f"erp_export:{iso(self.resend)}"],
            "go",
            f"the export of {iso(self.resend - timedelta(days=1))} sent again unchanged: nothing new",
        )
        sup = p["supplier"]
        doc_of = {doc["lines"][0][0]: doc for doc in self.cap_1}
        week = day_of(p["cap_1"]["date"]) - timedelta(days=day_of(p["cap_1"]["date"]).weekday())
        for pid, item, expected, what in zip(sup["ids"], sup["items"], ("supplier_declined", "late_delivery", "short_delivery", "rejected"),
                                             ("declines", f"delivers {sup['late_days']} working days late",
                                              f"delivers {sup['first_lot_pct']}% and never the rest", f"has {sup['reject_pct']}% rejected"), strict=True):  # fmt: skip
            self.plant(
                pid,
                "supplier",
                doc_of[item]["day"],
                keys(doc_of[item]),
                expected,
                f"SUP-006 {what} on the order for {item} (performance week {iso(week)})",
            )
        for m in self.manual:
            if m["case"] and m["planted"] in MANUAL_EXPECTED:
                self.plant(
                    m["case"],
                    "manual",
                    m["day"],
                    [case_key("manual", m["ref"])],
                    "go" if m["planted"] == "genuine" else "need_check_flag",
                    MANUAL_EXPECTED[m["planted"]],
                )
        self.edge_rows(keys)
        self.planted.sort(key=lambda r: (r["date"], r["id"]))

    def capped(self, docs: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """The documents of a daily-cap case that wait, by the policy's count and value, in request order."""
        count, value = int(self.policy["daily_cap_count"]), Decimal(self.policy["daily_cap_value"])
        price, done, total, out = self.contract_prices(), 0, Decimal(0), []
        for doc in docs:
            line = sum((q * price[i] for i, q in doc["lines"]), Decimal(0))
            if done < count and total + line <= value:
                done, total = done + 1, total + line
            else:
                out.append(doc)
        return out

    # -- the export days --------------------------------------------------------------------------------------------

    def choose_resend(self) -> None:
        """P-RESEND-1: the first working day after the first week that would carry nothing, whose day before carried a
        production order and no planted case, away from the stale weekends."""
        kits = {k for _, k, *_ in self.p["stock"]}
        planted = {doc["day"] for doc in self.prs if doc["case"]} | {m["day"] for m in self.manual}
        stale = {day_of(self.p[k]["saturday"]) + timedelta(days=n) for k in ("stale_1", "stale_2") for n in range(3)}
        for d in (d for d in daterange(self.first + timedelta(days=7), self.last) if d not in self.quiet):
            before = self.exports.get(d - timedelta(days=1), {}).get("production_order", [])
            if (self.working(d) and before and not self.exports.get(d) and d not in planted | stale
                    and d - timedelta(days=1) not in planted | stale and not any(o["product_code"] in kits for o in before)):  # fmt: skip
                self.resend = d
                return
        raise RuntimeError("no day for P-RESEND-1")

    def arrives_at(self) -> dict[date, str]:
        times = {d: at(d, self.r["export_at"]) for d in daterange(self.first, self.last)}
        for key in ("stale_1", "stale_2"):
            s = self.p[key]
            sat = day_of(s["saturday"])
            times[sat], times[sat + timedelta(days=1)] = at(sat, s["sat_at"]), ""
            times[sat + timedelta(days=2)] = at(sat + timedelta(days=2), s["monday_at"])
        return times

    def write_exports(self) -> dict[str, int]:
        times = self.arrives_at()
        assert self.resend is not None
        self.exports[self.resend] = copy.deepcopy(self.exports[self.resend - timedelta(days=1)])
        counts: dict[str, int] = defaultdict(int)
        for d, when in sorted(times.items()):
            if not when:
                if self.exports.get(d):
                    raise RuntimeError(f"demand on {d}, a day with no export")
                continue
            for name, header in ERP_FILES.items():
                counts[name] += write_rows(self.out / "replay" / "erp" / iso(d) / f"{name}.csv", header,
                                           self.exports.get(d, {}).get(name, []))  # fmt: skip
        write_rows(self.out / "replay" / "erp_export.csv", REPLAY_FILES["erp_export"],
                   [{"day": iso(d), "arrives_at": t} for d, t in sorted(times.items())])  # fmt: skip
        return dict(counts)

    # -- the store, suppliers, masters ------------------------------------------------------------------------------

    def open_po_arrival(self) -> None:
        """When the open orders of the cutoff deliver their rest: on the promised day, or the first working day of the
        window when that has passed; a supplier late by habit adds its days (the planted open orders are on time)."""
        head = {p["no"]: p for p in self.hist["po"]}
        planted = {v["po"]["no"] for v in self.placed.values() if v["po"]["status"] != "received"}
        for ln in self.hist["po_line"]:
            rest = Decimal(ln["qty"]) - Decimal(ln["received_qty"])
            if rest <= 0 or head[ln["po_no"]]["status"] in ("cancelled", "closed"):
                continue
            supplier = head[ln["po_no"]]["supplier_code"]
            day = max(day_of(ln["promised_date"]), self.cal.next_working(self.first, self.loc))
            R = sub_rng(self.seed, f"arrival:{ln['po_no']}:{ln['line_no']}")
            b = self.behaviour.get(supplier)
            if ln["po_no"] not in planted and b and not R.bern(b["on_time"]):
                day = self.plus(day, R.randint(*b["late"]))
            self.arrivals.append({"po_no": ln["po_no"], "po_line_no": ln["line_no"], "arrive_on": iso(day),
                                  "qty_received": self.qty(ln["item_code"], rest), "qty_rejected": self.qty(ln["item_code"], Decimal(0)),
                                  "reject_reason": ""})  # fmt: skip

    def stock_issues(self) -> list[dict[str, str]]:
        """The store's daily issues of spares (the profile's consumption), never in the quiet days, never more than a
        shelf that is only refilled `consumption_lag_working_days` after it reaches its reorder point (so the platform,
        refilling sooner, always has what is issued)."""
        R = sub_rng(self.seed, "consumption")
        lag = int(self.r["consumption_lag_working_days"])
        stock = {i: self.on_hand.get(i, Decimal(0)) for i in self.rp["history"]["consumption"]}
        coming: dict[date, dict[str, Decimal]] = defaultdict(lambda: defaultdict(Decimal))
        for a in self.arrivals:
            item = next(
                ln["item_code"]
                for ln in self.hist["po_line"]
                if (ln["po_no"], ln["line_no"]) == (a["po_no"], a["po_line_no"])
            )
            if item in stock:
                coming[day_of(a["arrive_on"])][item] += Decimal(a["qty_received"])
        on_order = {i: sum((c[i] for c in coming.values()), Decimal(0)) for i in stock}
        blocked, still = self.quiet | self.cut_days(), self.quiet | set(self.cap_days())
        rows: list[dict[str, str]] = []
        for d in daterange(self.first, self.last):
            for item, qty in coming.pop(d, {}).items():
                stock[item] += qty
                on_order[item] -= qty
            if not self.working(d):
                continue
            seq = 0
            for item, cfg in sorted(self.rp["history"]["consumption"].items()):
                want = Decimal(R.randint(*cfg["qty"])) if R.bern(cfg["chance"]) else Decimal(0)
                give = min(want, stock[item]) if d not in still else Decimal(0)
                if give > 0:
                    seq += 1
                    stock[item] -= give
                    rows.append({"date": iso(d), "item_code": item, "seq": str(seq), "location_code": self.loc,
                                 "qty": self.qty(item, give), "purpose": "consumption", "ref": ""})  # fmt: skip
                plan = self.plan[item]
                if d not in blocked and stock[item] + on_order[item] <= Decimal(plan["reorder_point"]):
                    order = Decimal(plan["max_qty"]) - stock[item] - on_order[item]
                    coming[self.plus(d, lag)][item] += order
                    on_order[item] += order
        return rows

    def quote_book(self) -> list[dict[str, str]]:
        """How each supplier answers an RFQ received on a day: its price at the cutoff plus the window's rise; the
        planted quotes on their days (P-LIM-3 and P-LIM-3B on one day each, so no other RFQ meets them)."""
        rise = 1 + Decimal(self.r["quote_rise_pct"]) / 100
        active = {s["code"] for s in self.m["supplier"] if s["status"] == "active"}
        offer: dict[tuple[str, str], tuple[Decimal, int, bool]] = {}  # (supplier, item): price, lead, quoted as given
        for row in self.m["price_record"]:
            if row["status"] == "active" and row["supplier_code"] in active:
                price = Decimal(row["price"]) if row["contract_code"] else q4(Decimal(row["price"]) * rise)
                offer[(row["supplier_code"], row["item_code"])] = (
                    price,
                    int(row["lead_days"]),
                    bool(row["contract_code"]),
                )
        for item, quoters in self.rp["history"].get("quoters", {}).items():
            for supplier, share in quoters.items():
                price = (Decimal(self.items[item]["standard_price"]) * Decimal(str(share))).quantize(Decimal("0.01"))
                offer.setdefault(
                    (supplier, item), (q4(price * rise), int(self.items[item]["default_lead_days"]), False)
                )
        for item in self.items:
            if self.items[item]["category_code"] == "MRO" and not any(i == item for _, i in offer):
                offer[("SUP-006", item)] = (
                    q4(Decimal(self.items[item]["standard_price"]) * rise),
                    int(self.items[item]["default_lead_days"]),
                    False,
                )
        for supplier, item, price in self.r["extra_quotes"]:
            offer[(supplier, item)] = (Decimal(price), int(self.items[item]["default_lead_days"]), True)
        p = self.p
        offer[(p["price_1"].get("supplier", "SUP-006"), p["price_1"]["item"])] = (
            Decimal(p["price_1"]["quote"]),
            5,
            True,
        )
        offer[(p["price_2"].get("supplier", "SUP-006"), p["price_2"]["item"])] = (
            Decimal(p["price_2"]["quote"]),
            5,
            True,
        )
        q = p["quote"]
        offer[(q["replies"], q["item"])] = (Decimal(q["price"]), int(self.items[q["item"]]["default_lead_days"]), True)
        offer[(q["silent"], q["item"])] = (Decimal(q["price"]), int(self.items[q["item"]]["default_lead_days"]), True)
        days_of: dict[tuple[str, str], dict[date, Decimal]] = defaultdict(dict)
        for key in ("lim_3", "lim_3b"):
            for supplier, price in p[key]["quotes"].items():
                days_of[(supplier, p[key]["item"])][day_of(p[key]["date"])] = Decimal(price)
        spans = {(s, i) for s, i, *_ in self.r["quote_spans"]}
        rows = []
        for supplier, item, start, end, unit, lead in self.r["quote_spans"]:
            R = sub_rng(self.seed, f"quote:{supplier}:{item}:{start}")
            b = self.behaviour.get(supplier, {"reply": [1, 2]})
            rows.append({"supplier_code": supplier, "item_code": item, "valid_from": start, "valid_to": end, "replies": "yes",
                         "reply_after_days": str(R.randint(*b["reply"])), "unit_price": unit, "lead_days": str(lead),
                         "valid_days": str(self.r["quote_valid_days"])})  # fmt: skip
        for (supplier, item), (price, lead, _) in sorted(offer.items()):
            if (supplier, item) in spans:
                continue
            R = sub_rng(self.seed, f"quote:{supplier}:{item}")
            b = self.behaviour.get(supplier, {"reply": [1, 2], "lead_extra": 0})
            replies = "no" if (supplier, item) == (q["silent"], q["item"]) else "yes"
            for start, end, unit in self.spans(sorted(days_of[(supplier, item)].items()), price):
                rows.append({"supplier_code": supplier, "item_code": item, "valid_from": iso(start), "valid_to": iso(end),
                             "replies": replies, "reply_after_days": str(R.randint(*b["reply"])), "unit_price": f"{unit:.4f}",
                             "lead_days": str(lead + int(b["lead_extra"])), "valid_days": str(self.r["quote_valid_days"])})  # fmt: skip
        return sorted(rows, key=lambda r: (r["supplier_code"], r["item_code"], r["valid_from"]))

    def spans(self, planted: list[tuple[date, Decimal]], price: Decimal) -> list[tuple[date, date, Decimal]]:
        """The window cut around single planted days: the usual price between them, the planted one on each."""
        out, start = [], self.first
        for d, unit in planted:
            if start < d:
                out.append((start, d - timedelta(days=1), price))
            out.append((d, d, unit))
            start = d + timedelta(days=1)
        if start <= self.last:
            out.append((start, self.last, price))
        return out

    def performance(self, pairs: list[tuple[str, str]]) -> list[dict[str, str]]:
        """How an order issued in a week is answered and delivered, per supplier and item, drawn from the supplier's
        habits in the history; the planted P-SUP rows on P-CAP-1's week. Only P-SUP-1 ever declines."""
        weeks = list(daterange(self.first - timedelta(days=self.first.weekday()), self.last))[::7]
        sup, cap = self.p["supplier"], day_of(self.p["cap_1"]["date"])
        cap_week = cap - timedelta(days=cap.weekday())
        planted = {item: n for n, item in enumerate(sup["items"])}
        rows = []
        for supplier, item in sorted(set(pairs)):
            b = self.behaviour.get(supplier)
            inspected = self.items[item]["inspection_required"] == "true"
            for week in weeks:
                R = sub_rng(self.seed, f"perf:{supplier}:{item}:{iso(week)}")
                row = {"supplier_code": supplier, "item_code": item, "week_start": iso(week), "ack_after_days": "1",
                       "answer": "accept", "date_change_days": "0", "delivery_offset_days": "0", "first_lot_pct": "100",
                       "second_lot_after_days": "", "reject_pct": "0", "reject_reason": ""}  # fmt: skip
                if supplier == "SUP-006" and week == cap_week and item in planted:
                    n = planted[item]
                    row.update([{"answer": "decline"}, {"delivery_offset_days": str(sup["late_days"])},
                                {"first_lot_pct": str(sup["first_lot_pct"])},
                                {"reject_pct": str(sup["reject_pct"]), "reject_reason": "Failed inspection: torn gaskets"}][n])  # fmt: skip
                elif b:
                    row["ack_after_days"] = str(R.randint(*b["ack"]))
                    if R.bern(b["date_change"]):
                        row.update(answer="later_date", date_change_days=str(R.randint(*b["slip"])))
                    if not R.bern(b["on_time"]):
                        row["delivery_offset_days"] = str(R.randint(*b["late"]))
                    if R.bern(b["part"]):
                        row.update(first_lot_pct=str(R.randint(50, 70)), second_lot_after_days=str(R.randint(4, 8)))
                    if inspected and R.bern(b["reject"]):
                        row.update(reject_pct=str(R.randint(5, 20)), reject_reason="Failed inspection")
                rows.append(row)
        return rows

    def events(self) -> list[dict[str, str]]:
        """Master changes on a day, at 00:00: P-BUD-1's budget cut and its restoring, P-DOC-1's expiry and renewal."""
        b, d = self.p["budget"], self.p["documents"]
        budget = [r for r in self.m["budget"] if r["cost_centre_code"] == b["cost_centre"] and r["gl_code"] == b["gl"]]
        months = [r for r in budget if b["months"][0] <= r["period"] <= b["months"][1]]

        def rows(amount: str | None, version: str) -> list[dict[str, str]]:
            return [{"cost_centre_code": r["cost_centre_code"], "gl_code": r["gl_code"], "location_code": r["location_code"],
                     "period": r["period"], "amount": amount or r["amount"], "version": version} for r in months]  # fmt: skip

        doc = next(
            r
            for r in self.m["supplier_document"]
            if (r["supplier_code"], r["doc_type"]) == (d["supplier"], d["doc_type"])
        )
        out = [
            (b["cut"], "budget_revised", {"reason": "Half-year review: the maintenance budget moved to the capital plan",
                                           "rows": rows(b["cut_to"], "2")}),
            (iso(day_of(d["expires"]) + timedelta(days=1)), "document_expired",
             {"supplier_code": d["supplier"], "doc_type": d["doc_type"], "number": doc["number"], "expired_on": d["expires"]}),
            (b["restore"], "budget_revised", {"reason": "The maintenance budget restored after the review", "rows": rows(None, "3")}),
            (d["renewed"], "document_renewed",
             {"supplier_code": d["supplier"], "doc_type": d["doc_type"], "number": doc["number"], "issued_on": d["renewed"],
              "expires_on": d["renewed_to"], "verified": "true"}),
        ]  # fmt: skip
        s = self.p["single"]
        out.append(
            (
                iso(self.first),
                "single_source",
                {
                    "item_code": s["item"],
                    "supplier_code": s["supplier"],
                    "reason": "Only maker of this gauge model approved by quality",
                },
            )
        )
        out.sort(key=lambda e: e[0])
        seq: dict[str, int] = defaultdict(int)
        result = []
        for day, kind, payload in out:
            seq[day] += 1
            result.append({"date": day, "seq": str(seq[day]), "kind": kind,
                           "payload": json.dumps(payload, sort_keys=True, separators=(",", ":"))})  # fmt: skip
        return result

    # -- all of it --------------------------------------------------------------------------------------------------

    def write(self) -> dict[str, int]:
        self.production()
        self.planted_requisitions()
        self.planted_manual()
        self.planted_edges()
        self.choose_resend()
        self.requests()
        self.number_requisitions()
        self.open_po_arrival()
        self.planted_rows()
        counts = self.write_exports()
        folder = self.out / "replay"
        quotes = self.quote_book()
        pairs = [(r["supplier_code"], r["item_code"]) for r in quotes]
        policy = [{"key": k, "value": v, "source": s} for k, v, s in self.r["policy"]]
        alt = [{**row, "value": self.r["policy_alt"].get(row["key"], row["value"]),
                "source": "policy-alt: " + ("changed for E-RP5" if row["key"] in self.r["policy_alt"] else row["source"])}
               for row in policy]  # fmt: skip
        manual = [{"ref": m["ref"], "date": iso(m["day"]), "requester": m["requester"], "item_code": m["item"],
                   "qty": self.qty(m["item"], m["qty"]), "need_by": iso(self.manual_need_by(m)), "location_code": self.loc,
                   "cost_centre_code": self.cost_centre(m["item"]), "note": m["note"], "planted": m["planted"], "priority": m.get("priority", "normal")}
                  for m in self.manual]  # fmt: skip
        tables = {
            "stock_issue": self.stock_issues(),
            "manual_request": manual,
            "quote_book": quotes,
            "performance": self.performance(pairs),
            "open_po_arrival": self.arrivals,
            "events": self.events(),
            "people": [
                dict(zip(REPLAY_FILES["people"].split(","), (str(v) for v in row), strict=True))
                for row in self.r["people"]
            ],
            "policy": policy,
            "policy-alt": alt,
            "planted": self.planted,
        }
        for name, rows in tables.items():
            counts[name] = write_rows(folder / f"{name}.csv", REPLAY_FILES[name], rows)
        counts["erp_export"] = len(self.arrives_at())
        return counts


MANUAL_NOTES = {
    "genuine": "Sensor on the CNC lathe door failed; none in the store",
    "stock_covers": "Fastener kits for the assembly line",
    "already_ordered": "Encoder for the CNC spindle",
    "unusual_qty": "Limit switches for the conveyor",
    "unusual_price": "Pressure gauge for the test bench; the dealer quoted Rs 9,800",
}
MANUAL_EXPECTED = {
    "genuine": "nothing covers it and it is under the limit: goes on",
    "stock_covers": "free stock covers it by the need-by date: need_check_flag to the requester and the manager",
    "already_ordered": "the open order of the cutoff arrives before the need-by date: need_check_flag",
    "unusual_qty": "far above the usual quantity: need_check_flag (judged from step 6, Q3)",
    "unusual_price": "the price the requester expects is far from the estimate: need_check_flag (judged from step 6, Q3)",
}


# ---- build ------------------------------------------------------------------------------------------------------------


def fresh(out: Path) -> None:
    """An empty output folder; an existing one is removed only when it is a dataset (it has a manifest)."""
    if out.exists():
        if not (out / "manifest.json").exists() and any(out.iterdir()):
            raise RuntimeError(f"{out} is not empty and holds no dataset: not removed")
        shutil.rmtree(out)
    out.mkdir(parents=True)


def build(profile: Any, out: Path) -> dict[str, dict[str, int]]:
    """The whole replay dataset of a profile with a `replay:` section."""
    import company_profile  # the module that runs this one; imported here so neither imports the other at load

    rp = replay_profile(profile)
    fresh(out)
    master = company_profile.MasterWriter(rp, out).write()
    plant_master(rp.replay, out)
    inputs = write_inputs(rp, out)
    history, placed = write_history(rp, out)
    replay = Window(rp, out, placed).write()
    manifest = {
        "dataset": rp.dataset,
        "profile": profile.name,
        "replay": True,
        "description": rp["description"],
        "seed": rp.replay["seed"],
        "history": {"start": rp.replay["start"], "cutoff": rp.replay["cutoff"]},
        "window": list(rp.replay["window"]),
        "rows": master,
        "inputs": inputs,
        "history_rows": history,
        "replay_rows": replay,
        "hash_method": HASH_METHOD,
        "dataset_hash": dataset_hash(out),
    }
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return {"master": master, "inputs": inputs, "history": history, "replay": replay}


# ---- checks -----------------------------------------------------------------------------------------------------------

EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
PHONE = re.compile(r"\+91[ -]?\d[\d ]{4,}")
PAN = re.compile(r"(?<![A-Z])[A-Z]{5}\d{4}[A-Z](?![A-Z])")
HEX_COLUMNS = {"document_hash", "irn", "signed_qr_ref", "ack_no", "message_id", "in_reply_to"}
STORE_CHECK = "05:30"  # the harness's store-check slot (spec 4.2), where freshness is judged first each day


class Checker:
    """What is wrong with a replay dataset, in plain words (spec section 2): its shape, the safety rules, every planted
    case's figures, the builds counted once, the volumes, and the hash."""

    def __init__(self, out: Path, profile: Any) -> None:
        self.out, self.profile = out, profile
        self.rp = replay_profile(profile)
        self.r, self.p = self.rp.replay, self.rp.replay["planted"]
        self.problems: list[str] = []
        self.m = {p.stem: read(p) for p in (out / "master").glob("*.csv")}
        self.h = {name: read(out / "history" / f"{name}.csv") for name in ("po", "po_line")}
        self.f = {
            name: read(out / "replay" / f"{name}.csv")
            for name in REPLAY_FILES
            if (out / "replay" / f"{name}.csv").exists()
        }
        self.items = {r["code"]: r for r in self.m["item"]}
        self.cal = Calendar(self.m["location"])
        self.loc = self.m["location"][0]["code"]
        self.first, self.last = (day_of(d) for d in self.r["window"])
        self.policy = {r["key"]: r["value"] for r in self.f.get("policy", [])}
        self.on_hand = {str(it["code"]): Decimal(str(it["on_hand"])) for it in self.rp["items"] if "on_hand" in it}
        self.exports: dict[date, dict[str, list[dict[str, str]]]] = {}
        for folder in sorted((out / "replay" / "erp").glob("*")) if (out / "replay" / "erp").is_dir() else []:
            self.exports[day_of(folder.name)] = {p.stem: read(p) for p in folder.glob("*.csv")}
        self.planted = {r["id"]: r for r in self.f.get("planted", [])}
        resend = self.planted.get("P-RESEND-1", {}).get("date", "")  # its rows are the day before's sent again
        self.pr_rows = {(r["pr_no"], r["line_no"]): (d, r) for d, files in self.exports.items() if iso(d) != resend
                        for r in files.get("erp_pr", [])}  # fmt: skip
        self.contract = {r["item_code"]: (r["contract_code"], Decimal(r["price"])) for r in self.m["price_record"]
                         if r["contract_code"] and r["status"] == "active"}  # fmt: skip

    def bad(self, text: str) -> None:
        if len(self.problems) < 200:
            self.problems.append(text)

    def run(self, rebuild: bool) -> list[str]:
        import company_profile

        self.problems += company_profile.check(self.out, self.rp)
        for step in (self.files, self.safety, self.formats, self.builds, self.volumes, self.alone, self.quiet, self.duplicates,
                     self.limits, self.caps, self.stale, self.budget, self.documents, self.prices, self.quotes,
                     self.dup_resend, self.suppliers, self.manual, self.stock_cases, self.route_cases, self.tier_cases,
                     self.contracts, self.hash):  # fmt: skip
            if not self.problems:
                step()
        if rebuild and not self.problems:
            self.again()
        return self.problems

    # -- helpers --

    def lines_of(self, pid: str) -> list[tuple[date, dict[str, str]]]:
        """The ERP requisition lines a planted case names."""
        out = []
        for ref in self.planted[pid]["refs"].split(";"):
            kind, doc, line = ref.split(":")
            if kind == "erp_pr":
                out.append(self.pr_rows[(doc, line)])
        return out

    def demand_before(self, item: str, day: date) -> Decimal:
        """What the window's exports ask of an item (bought or from stock) before a day."""
        total = Decimal(0)
        for d, files in self.exports.items():
            if d < day:
                total += sum(
                    (Decimal(r["qty"]) for n in PURCHASE_DEMAND for r in files.get(n, []) if r["item_code"] == item),
                    Decimal(0),
                )
        return total

    def open_supply(self, item: str) -> Decimal:
        line_item = {(ln["po_no"], ln["line_no"]): ln["item_code"] for ln in self.h["po_line"]}
        return sum(
            (
                Decimal(a["qty_received"])
                for a in self.f["open_po_arrival"]
                if line_item[(a["po_no"], a["po_line_no"])] == item
            ),
            Decimal(0),
        )

    def bought_in_history(self, item: str) -> bool:
        return any(ln["item_code"] == item for ln in self.h["po_line"])

    def value(self, lines: list[tuple[date, dict[str, str]]], price: dict[str, Decimal]) -> Decimal:
        return sum(
            ((Decimal(r["qty"]) * price[r["item_code"]]).quantize(Decimal("0.01")) for _, r in lines), Decimal(0)
        )

    def expect(self, pid: str, code: str) -> None:
        if self.planted.get(pid, {}).get("expected") != code:
            self.bad(f"planted.csv: {pid} should expect {code}")

    # -- shape, safety, formats --

    def files(self) -> None:
        for name, header in REPLAY_FILES.items():
            path = self.out / "replay" / f"{name}.csv"
            if not path.exists():
                self.bad(f"replay/{name}.csv is missing")
                continue
            with path.open(encoding="utf-8") as f:
                if f.readline().rstrip("\n") != header:
                    self.bad(f"replay/{name}.csv header differs from the spec")
        days = [day_of(r["day"]) for r in self.f.get("erp_export", [])]
        if days != list(daterange(self.first, self.last)):
            self.bad("replay/erp_export.csv does not list every day of the window once, in order")
        sent = {day_of(r["day"]) for r in self.f.get("erp_export", []) if r["arrives_at"]}
        if sent != set(self.exports):
            self.bad("the days with an export and the folders of replay/erp/ differ")
        for d in sorted(self.exports):
            for name, header in ERP_FILES.items():
                path = self.out / "replay" / "erp" / iso(d) / f"{name}.csv"
                with path.open(encoding="utf-8") as f:
                    if f.readline().rstrip("\n") != header:
                        self.bad(f"replay/erp/{iso(d)}/{name}.csv is missing or its header is not the template's")

    def safety(self) -> None:
        """PANs carry 0000, emails end in .example, phones are +91 00000 ..., in every file of the dataset."""
        for path in sorted(self.out.rglob("*")):
            if path.suffix not in (".csv", ".json") or not path.is_file():
                continue
            where = path.relative_to(self.out).as_posix()
            if path.suffix == ".csv":  # hashes and e-invoice references are hex, not PANs
                text = "\n".join(v for r in read(path) for k, v in r.items() if k not in HEX_COLUMNS)
            else:
                text = path.read_text(encoding="utf-8")
            for email in EMAIL.findall(text):
                if not email.endswith(".example") and not email.endswith(".example>"):
                    self.bad(f"{where}: email {email} does not end in .example")
            for phone in PHONE.findall(text):
                if not phone.replace("-", " ").startswith("+91 00000"):
                    self.bad(f"{where}: phone {phone.strip()} is not +91 00000 ...")
            for pan in PAN.findall(text):
                if pan[5:9] != "0000":
                    self.bad(f"{where}: PAN {pan} does not carry 0000")

    def formats(self) -> None:
        def qty_ok(item: str, text: str) -> bool:
            return text == qty_text(Decimal(text), self.items[item]["base_uom"])

        for d, files in self.exports.items():
            for name in ("mrp_result", "erp_pr"):
                for r in files.get(name, []):
                    if not qty_ok(r["item_code"], r["qty"]) or r["unit"] != self.items[r["item_code"]]["base_uom"]:
                        self.bad(
                            f"replay/erp/{iso(d)}/{name}: {r['item_code']} quantity {r['qty']} {r['unit']} is not in the item's unit format"
                        )
            for r in files.get("production_order_line", []):
                if r["qty"] != f"{Decimal(r['qty']).quantize(QTY)}":
                    self.bad(f"replay/erp/{iso(d)}/production_order_line: {r['qty']} has not three decimals")
        if any(r["basis"] != "net" for _, r in self.pr_rows.values()):
            self.bad(
                "an ERP requisition line is not basis net: the ERP's requisitions are bought as asked (spec 3 rule 2)"
            )
        for name in ("stock_issue", "manual_request"):
            for r in self.f[name]:
                if not qty_ok(r["item_code"], r["qty"]):
                    self.bad(f"replay/{name}: {r['item_code']} quantity {r['qty']} is not in the item's unit format")
        for r in self.f["quote_book"]:
            if not re.fullmatch(r"\d+\.\d{4}", r["unit_price"]):
                self.bad(
                    f"replay/quote_book: {r['supplier_code']} {r['item_code']} price {r['unit_price']} has not four places"
                )
        for r in self.f["policy"] + self.f["policy-alt"]:
            if r["key"] in ("autopilot_limit", "daily_cap_value", "agree_above", "reorder_line_below", "two_quotes_from",
                            "three_quotes_above") and not re.fullmatch(r"\d+\.\d{2}", r["value"]):  # fmt: skip
                self.bad(f"policy {r['key']} {r['value']} is not rupees and paise")
        keys = [r["key"] for r in self.f["policy"]]
        if keys != [r["key"] for r in self.f["policy-alt"]]:
            self.bad("policy-alt.csv does not have the keys of policy.csv")
        changed = {
            r["key"] for r, a in zip(self.f["policy"], self.f["policy-alt"], strict=False) if r["value"] != a["value"]
        }
        if changed != {"autopilot_limit", "daily_cap_count", "daily_cap_value", "price_check_pct", "freshness_hours"}:
            self.bad(
                f"policy-alt.csv changes {sorted(changed)}, not the limit, the caps, the price check and freshness"
            )

    # -- builds and volumes --

    def builds(self) -> None:
        """A build is a production order (with its sales order) or part of a month's plan and its MRP lines, never both;
        the lines are the bill of materials times the quantity."""
        bom = read(self.out / "inputs" / "bom.csv")
        orders, sales, plans, mrp = [], {}, defaultdict(dict), defaultdict(list)
        for d, files in self.exports.items():
            if d == self.resend_day():
                continue  # P-RESEND-1 sends a day again: its rows are not new builds
            orders += files.get("production_order", [])
            sales.update({r["order_no"]: r for r in files.get("sales_order", [])})
            for r in files.get("demand_plan", []):
                plans[r["plan_no"]][r["product_code"]] = Decimal(r["qty"])
            for r in files.get("mrp_result", []):
                mrp[r["plan_no"]].append(r)
            if files.get("production_order") or files.get("production_order_line"):
                sent = {o["order_no"] for o in files.get("production_order", [])}
                wanted = [{**ln, "status": ""} for ln in production_lines(bom, files.get("production_order", []))]
                got = [r for r in files.get("production_order_line", []) if r["order_no"] in sent]
                if wanted != got:
                    self.bad("a production order's lines are not the bill of materials times its quantity")
        for o in orders:
            so = sales.get(o["reason"])
            if so is None or so["qty"] != o["qty"] or so["product_code"] != o["product_code"]:
                self.bad(f"production order {o['order_no']} is not one sales order's build (reason {o['reason']})")
        if len({o["reason"] for o in orders}) != len(orders):
            self.bad("one sales order has two production orders")
        for plan_no, lines in mrp.items():
            plan = plans.get("DP-" + plan_no.removeprefix("MRP-"), {})
            want: dict[str, Decimal] = defaultdict(Decimal)
            for b in bom:
                if b["product_code"] in plan:
                    want[b["item_code"]] += Decimal(b["qty"]) * plan[b["product_code"]]
            if {r["item_code"]: Decimal(r["qty"]) for r in lines} != dict(want):
                self.bad(f"{plan_no} is not the bill of materials times its month's plan")
        if any(not o["reason"].startswith("SO-") for o in orders):
            self.bad("a production order of the window is for a demand plan: its build would be counted twice")

    def volumes(self) -> None:
        kits = {k for _, k, *_ in self.p["stock"]}
        sales = sum(
            1
            for d, f in self.exports.items()
            if d != self.resend_day()
            for o in f.get("production_order", [])
            if o["product_code"] not in kits
        )
        low, high = self.r["production"]["sales_orders"]
        if not low <= sales <= high:
            self.bad(f"{sales} sales-driven production orders, not {low}-{high}")
        runs = {r["plan_no"] for f in self.exports.values() for r in f.get("mrp_result", [])}
        if len(runs) != 3:
            self.bad(f"{len(runs)} MRP runs, not three")
        planted_prs = {
            ref.split(":")[1]
            for r in self.planted.values()
            for ref in r["refs"].split(";")
            if ref.startswith("erp_pr:")
        }
        own = [r for (pr, _), (d, r) in self.pr_rows.items() if pr not in planted_prs and d != self.resend_day()]
        lo, hi = self.r["erp_pr_lines"]
        if not lo <= len(own) <= hi:
            self.bad(f"{len(own)} ERP requisition lines besides the planted ones, not {lo}-{hi}")
        if not 10 <= len(self.f["manual_request"]) <= 14:
            self.bad(f"{len(self.f['manual_request'])} requests typed in, not about 12")
        lines = sum(
            len(f.get(n, [])) for d, f in self.exports.items() if d != self.resend_day() for n in PURCHASE_DEMAND
        )
        lines += len(self.f["manual_request"]) + len(self.f["stock_issue"])
        if not 300 <= lines <= 450:
            self.bad(f"{lines} demand lines in all, not 300-450")

    def alone(self) -> None:
        """A planted requisition line is the only demand for its item on its day, so the store check cannot put it on
        one line with another (the combining window)."""
        for pid, row in self.planted.items():
            for d, line in self.lines_of(pid) if "erp_pr:" in row["refs"] else []:
                for name in PURCHASE_DEMAND:
                    for r in self.exports[d].get(name, []):
                        if r["item_code"] == line["item_code"] and r is not line and (pid != "P-DUP-1"):
                            self.bad(f"{pid}: other demand for {line['item_code']} arrives with it on {iso(d)}")

    def resend_day(self) -> date:
        return day_of(self.planted["P-RESEND-1"]["date"])

    def quiet(self) -> None:
        """Before each daily-cap day nothing new arrives: no demand to buy, no request typed in, no issue; on the day
        itself only the planted requisitions."""
        quiet_working = int(self.r["quiet_working_days"])
        for pid in ("P-CAP-1", "P-CAP-2"):
            cap = day_of(self.planted[pid]["date"])
            mine = {r["pr_no"] for _, r in self.lines_of(pid)}
            days = set(daterange(self.cal.add_working(cap, -quiet_working, self.loc), cap))
            for d in days:
                for name in PURCHASE_DEMAND:
                    for r in self.exports.get(d, {}).get(name, []):
                        if r.get("pr_no") not in mine and not self._planted_quiet(r, d):
                            self.bad(f"{pid}: {name} row of {r['item_code']} arrives on {iso(d)}, a quiet day")
            for r in self.f["manual_request"] + self.f["stock_issue"]:
                if day_of(r["date"]) in days:
                    self.bad(f"{pid}: {r['item_code']} typed in or issued on {r['date']}, a quiet day")

    def _planted_quiet(self, row: dict[str, str], d: date) -> bool:
        """P-LIM-3 and P-LIM-3B arrive on quiet days on purpose: their orders are issued before the cap day (by the RFQ
        deadline) or by a person."""
        for pid in ("P-LIM-3", "P-LIM-3B"):
            if any(r is row for _, r in self.lines_of(pid)):
                return True
        return False

    def duplicates(self) -> None:
        """Two requisition or typed-in lines of one item at one place within the duplicate window only for P-DUP-1."""
        window = int(self.policy["duplicate_window_days"])
        seen: dict[str, list[tuple[date, str]]] = defaultdict(list)
        resend = self.resend_day()
        for (pr, line), (d, r) in self.pr_rows.items():
            if d != resend:
                seen[r["item_code"]].append((d, f"erp_pr:{pr}:{line}"))
        for r in self.f["manual_request"]:
            seen[r["item_code"]].append((day_of(r["date"]), f"manual:{r['ref']}:1"))
        dup = set(self.planted["P-DUP-1"]["refs"].split(";"))
        for item, marks in seen.items():
            marks.sort()
            for (a, ka), (b, kb) in zip(marks, marks[1:], strict=False):
                if (b - a).days <= window and not {ka, kb} <= dup:
                    self.bad(f"{item}: {ka} and {kb} are {(b - a).days} days apart, an unplanned duplicate")
        (a, first), (b, second) = self.lines_of("P-DUP-1")
        top = Decimal(next(r["max_qty"] for r in self.m["item_location"] if r["item_code"] == first["item_code"]))
        if (
            first["item_code"] != second["item_code"]
            or (b - a).days > window
            or min(Decimal(first["qty"]), Decimal(second["qty"])) <= top
        ):
            self.bad("P-DUP-1: not one item twice within the window, each above what the shelf can hold")
        self.expect("P-DUP-1", "duplicate")

    # -- the planted figures --

    def limits(self) -> None:
        limit = Decimal(self.policy["autopilot_limit"])
        lim1 = self.lines_of("P-LIM-1")
        prices = {i: p for i, (_, p) in self.contract.items()}
        if self.value(lim1, prices) != Decimal(self.p["lim_1"]["value"]) or self.value(lim1, prices) > limit:
            self.bad(
                f"P-LIM-1: the request at contract prices is {self.value(lim1, prices)}, not {self.p['lim_1']['value']}"
            )
        ((day, lim2),) = self.lines_of("P-LIM-2")
        last = last_paid(self.h["po"], self.h["po_line"], lim2["item_code"], iso(day))
        if (
            last != Decimal("500.0001")
            or lim2["item_code"] in self.contract
            or self.demand_before(lim2["item_code"], day)
        ):
            self.bad(f"P-LIM-2: last price paid {last}, a contract, stock or other demand for {lim2['item_code']}")
        elif (Decimal(lim2["qty"]) * last).quantize(Decimal("0.01")) != Decimal(self.p["lim_2"]["value"]):
            self.bad(f"P-LIM-2: the request is not Rs {self.p['lim_2']['value']}")
        self.expect("P-LIM-1", "go")
        self.expect("P-LIM-2", "over_limit_request")
        self.lim_3()

    def lim_3(self) -> None:
        """Both P-LIM-3 cases: the lowest quote times the quantity is the limit and a paisa over it; their days meet no
        other RFQ of the item; the item's stock is used up before; and every price that can be the last one paid before
        them lies between the guard (so all quotes pass the price check) and the lowest quote (so the estimate stays
        within the limit)."""
        guard, pct = Decimal(self.r["guard_order"]["at_least"]), Fraction(self.policy["price_check_pct"]) / 100
        for key, pid in (("lim_3", "P-LIM-3"), ("lim_3b", "P-LIM-3B")):
            ((day, row),) = self.lines_of(pid)
            item, qty = row["item_code"], Decimal(row["qty"])
            book = [r for r in self.f["quote_book"] if r["item_code"] == item]
            today = [r for r in book if r["valid_from"] == r["valid_to"] == iso(day) and r["replies"] == "yes"]
            if sorted(Decimal(r["unit_price"]) for r in today) != sorted(
                Decimal(v) for v in self.p[key]["quotes"].values()
            ):
                self.bad(f"{pid}: the quote book of {iso(day)} is not the planted quotes")
                continue
            low = min(Decimal(r["unit_price"]) for r in today)
            if (low * qty).quantize(Decimal("0.01")) != Decimal(self.p[key]["value"]):
                self.bad(f"{pid}: the lowest quote gives Rs {(low * qty):.2f}, not {self.p[key]['value']}")
            if any(Fraction(r["unit_price"]) > Fraction(str(guard)) * (1 + pct) for r in today):
                self.bad(f"{pid}: a quote is more than {self.policy['price_check_pct']}% above the guard {guard}")
            history_last = last_paid(self.h["po"], self.h["po_line"], item)
            earlier = [r for r in book if day_of(r["valid_from"]) < day and r["replies"] == "yes"]
            if history_last is None or history_last < guard or any(Decimal(r["unit_price"]) < guard for r in earlier):
                self.bad(
                    f"{pid}: a price before the case is below {guard}: the last one paid could fail the price check"
                )
            lowest: dict[str, Decimal] = {}  # the price an RFQ of each span of the book is awarded at
            for r in earlier:
                lowest[r["valid_from"]] = min(
                    lowest.get(r["valid_from"], Decimal(r["unit_price"])), Decimal(r["unit_price"])
                )
            if history_last is not None and max([history_last, *lowest.values()]) * qty > Decimal(
                self.policy["autopilot_limit"]
            ):
                self.bad(f"{pid}: a price before the case would put the estimate above the limit")
            prev = self.cal.prev_working(day - timedelta(days=1), self.loc)
            for d in daterange(prev, day):
                for name in PURCHASE_DEMAND:
                    if any(r["item_code"] == item and r is not row for r in self.exports.get(d, {}).get(name, [])):
                        self.bad(f"{pid}: other demand for {item} on {iso(d)} could meet the planted quotes")
        self.expect("P-LIM-3", "go")
        self.expect("P-LIM-3B", "over_limit_po")

    def caps(self) -> None:
        count, cap_value = int(self.policy["daily_cap_count"]), Decimal(self.policy["daily_cap_value"])
        limit = Decimal(self.policy["autopilot_limit"])
        prices = {i: p for i, (_, p) in self.contract.items()}
        for pid, goes in (("P-CAP-1", count), ("P-CAP-2", 10)):
            lines = self.lines_of(pid)
            values = [self.value([ln], prices) for ln in lines]
            docs = [r["pr_no"] for _, r in lines]
            if len({r["item_code"] for _, r in lines}) != len(lines) or len(set(docs)) != len(docs):
                self.bad(f"{pid}: not one item per requisition")
            if any(v > limit for v in values) or any(r["item_code"] not in self.contract for _, r in lines):
                self.bad(f"{pid}: a line is above the limit or has no contract price")
            issued, total = 0, Decimal(0)
            for v in values:
                if issued < count and total + v <= cap_value:
                    issued, total = issued + 1, total + v
            if issued != goes:
                self.bad(f"{pid}: {issued} go by Autopilot, not {goes}")
        lines2 = self.lines_of("P-CAP-2")
        if len(lines2) != 11 or {self.value([ln], prices) for ln in lines2} != {Decimal(self.p["cap_2"]["value"])}:
            self.bad("P-CAP-2: not eleven orders of exactly Rs 50,000.00")
        elif sum((self.value([ln], prices) for ln in lines2[:10]), Decimal(0)) != cap_value:
            self.bad("P-CAP-2: the first ten are not exactly the daily cap in rupees")
        if len(self.lines_of("P-CAP-1")) != count + 2:
            self.bad("P-CAP-1: not two more lines than the daily count")
        self.expect("P-CAP-1", "daily_cap")
        self.expect("P-CAP-2", "daily_cap")

    def stale(self) -> None:
        hours = Decimal(self.policy["freshness_hours"])
        when = {day_of(r["day"]): r["arrives_at"] for r in self.f["erp_export"]}
        for key, pid, fresh in (("stale_1", "P-STALE-1", True), ("stale_2", "P-STALE-2", False)):
            s = self.p[key]
            sat = day_of(s["saturday"])
            sun, mon = sat + timedelta(days=1), sat + timedelta(days=2)
            if sat.weekday() != 5 or when[sun] or not when[sat] or not when[mon]:
                self.bad(f"{pid}: not an export on Saturday, none on Sunday and one on Monday")
                continue
            age = (
                datetime.fromisoformat(at(mon, STORE_CHECK)) - datetime.fromisoformat(when[sat])
            ).total_seconds() / 3600
            late = datetime.fromisoformat(when[mon]) > datetime.fromisoformat(at(mon, STORE_CHECK))
            if (Decimal(str(age)) <= hours) != fresh or not late:
                self.bad(f"{pid}: the Monday store check sees data {age} hours old")
            if fresh and Decimal(str(age)) != hours:
                self.bad(f"{pid}: not exactly {hours} hours at the Monday store check")
            if not fresh and not datetime.fromisoformat(when[mon]) > datetime.fromisoformat(at(mon, "09:00")):
                self.bad(f"{pid}: the Monday export is not after the 09:00 run")
        self.expect("P-STALE-1", "go")
        self.expect("P-STALE-2", "stale_data")

    def budget(self) -> None:
        b = self.p["budget"]
        ((day, row),) = self.lines_of("P-BUD-1")
        cut = next(
            json.loads(e["payload"])
            for e in self.f["events"]
            if e["kind"] == "budget_revised" and e["date"] == b["cut"]
        )
        last = budget_last_month(day, self.rp["settings"])  # the check counts to the end of the budget period
        year = sum((Decimal(r["amount"]) for r in cut["rows"] if r["period"] <= last), Decimal(0))
        asked = Decimal(row["qty"]) * Decimal(self.items[row["item_code"]]["standard_price"])
        if (
            not b["cut"] <= iso(day) < b["restore"]
            or self.bought_in_history(row["item_code"])
            or row["item_code"] in self.contract
        ):
            self.bad("P-BUD-1: not between the cut and the restoring, or its estimate is not the standard price")
        if asked <= year:
            self.bad(f"P-BUD-1: the request of Rs {asked} fits the revised year-to-date budget of Rs {year}")
        if self.items[row["item_code"]]["category_code"] != "MRO":
            self.bad("P-BUD-1: not a maintenance request")
        self.expect("P-BUD-1", "no_budget")

    def documents(self) -> None:
        d = self.p["documents"]
        doc = [
            r
            for r in self.m["supplier_document"]
            if (r["supplier_code"], r["doc_type"]) == (d["supplier"], d["doc_type"])
        ]
        if len(doc) != 1 or doc[0]["expires_on"] != d["expires"]:
            self.bad(f"P-DOC-1: {d['supplier']}'s {d['doc_type']} does not expire on {d['expires']} in the master")
        kinds = {(e["kind"], e["date"]) for e in self.f["events"]}
        if ("document_expired", iso(day_of(d["expires"]) + timedelta(days=1))) not in kinds or (
            "document_renewed",
            d["renewed"],
        ) not in kinds:
            self.bad("P-DOC-1: the expiry and the renewal are not in events.csv")
        others = [r for r in self.m["supplier_document"] if r["expires_on"] and r["supplier_code"] != d["supplier"]
                  and r["doc_type"] in ("pan", "gst_cert", "udyam") and r["expires_on"] <= iso(self.last)]  # fmt: skip
        if others:
            self.bad("another supplier's required document expires in the window")
        self.expect("P-DOC-1", "supplier_documents")

    def prices(self) -> None:
        for pid, want, code in (("P-PRICE-1", Fraction(10), "go"), ("P-PRICE-2", Fraction(1001, 100), "price_jump")):
            ((day, row),) = self.lines_of(pid)
            item = row["item_code"]
            last = last_paid(self.h["po"], self.h["po_line"], item, iso(day))
            offers = [r for r in self.f["quote_book"] if r["item_code"] == item and r["replies"] == "yes"]
            if last is None or len(offers) != 1:
                self.bad(f"{pid}: {item} needs one past price and one quote")
                continue
            pct = (Fraction(offers[0]["unit_price"]) / Fraction(str(last)) - 1) * 100
            if pct != want or (pct > Fraction(self.policy["price_check_pct"])) != (code == "price_jump"):
                self.bad(f"{pid}: the quote is {float(pct)}% above the last price paid, not {float(want)}%")
            past = max(
                p["created_at"][:10]
                for p in self.h["po"]
                if any(ln["po_no"] == p["no"] and ln["item_code"] == item for ln in self.h["po_line"])
            )
            if (day - day_of(past)).days <= int(self.policy["reorder_within_days"]) or self.demand_before(item, day):
                self.bad(f"{pid}: a safe reorder or other demand could decide the price")
            self.expect(pid, code)

    def quotes(self) -> None:
        q = self.p["quote"]
        ((day, row),) = self.lines_of("P-QUOTE-1")
        item = row["item_code"]
        value = Decimal(row["qty"]) * Decimal(self.items[item]["standard_price"])  # bought as asked (basis net)
        if not Decimal(self.policy["two_quotes_from"]) <= value <= Decimal(self.policy["three_quotes_above"]):
            self.bad(f"P-QUOTE-1: the request of Rs {value} does not need exactly two quotes")
        book = [
            r for r in self.f["quote_book"] if r["item_code"] == item and r["valid_from"] <= iso(day) <= r["valid_to"]
        ]
        if sorted((r["supplier_code"], r["replies"]) for r in book) != sorted(
            [(q["replies"], "yes"), (q["silent"], "no")]
        ):
            self.bad("P-QUOTE-1: not one supplier quoting and one silent")
        if (
            self.bought_in_history(item)
            or self.demand_before(item, day)
            or self.open_supply(item)
            or len(self.lines_of("P-QUOTE-1")) != 1
        ):
            self.bad("P-QUOTE-1: other demand, supply or a past price for the item")
        self.expect("P-QUOTE-1", "too_few_quotes")

    def dup_resend(self) -> None:
        d = self.resend_day()
        folder, before = self.out / "replay" / "erp" / iso(d), self.out / "replay" / "erp" / iso(d - timedelta(days=1))
        if not all((folder / f"{n}.csv").read_bytes() == (before / f"{n}.csv").read_bytes() for n in ERP_FILES):
            self.bad("P-RESEND-1: the export is not the day before's sent again")
        if not self.exports[d].get("production_order"):
            self.bad("P-RESEND-1: the export sent again carries no production order")
        self.expect("P-RESEND-1", "go")

    def suppliers(self) -> None:
        sup = self.p["supplier"]
        cap = day_of(self.planted["P-CAP-1"]["date"])
        week = iso(cap - timedelta(days=cap.weekday()))
        row = {(r["supplier_code"], r["item_code"], r["week_start"]): r for r in self.f["performance"]}
        want = [("answer", "decline"), ("delivery_offset_days", str(sup["late_days"])),
                ("first_lot_pct", str(sup["first_lot_pct"])), ("reject_pct", str(sup["reject_pct"]))]  # fmt: skip
        for pid, item, (field, value), code in zip(sup["ids"], sup["items"], want, ("supplier_declined", "late_delivery", "short_delivery", "rejected"), strict=True):  # fmt: skip
            r = row.get(("SUP-006", item, week))
            if r is None or r[field] != value:
                self.bad(f"{pid}: performance of SUP-006 for {item} in the week of {week} is not planted")
            self.expect(pid, code)
        if row[("SUP-006", sup["items"][2], week)]["second_lot_after_days"]:
            self.bad("P-SUP-3: the rest of the short delivery comes after all")
        if self.items[sup["items"][3]]["inspection_required"] != "true":
            self.bad("P-SUP-4: the item is not inspected")
        if sum(1 for r in self.f["performance"] if r["answer"] == "decline") != 1:
            self.bad("a supplier declines an order besides P-SUP-1")

    def manual(self) -> None:
        typed = {r["ref"]: r for r in self.f["manual_request"]}
        kinds = {r["planted"]: r for r in typed.values() if r["planted"] in MANUAL_EXPECTED}
        if sorted(kinds) != sorted(MANUAL_EXPECTED):
            self.bad("manual_request.csv does not have one planted request of each kind")
            return
        store = {u["user_code"] for u in self.m["user_role"] if u["role"] == "store"}
        if any(r["requester"] in store for r in typed.values()):
            self.bad("a request is typed in by the store, who receives the goods")
        g, s, a = kinds["genuine"], kinds["stock_covers"], kinds["already_ordered"]
        if (
            self.on_hand.get(g["item_code"])
            or self.open_supply(g["item_code"])
            or self.demand_before(g["item_code"], self.last)
        ):
            self.bad("P-MAN-1: something covers the genuine request")
        if Decimal(s["qty"]) > self.on_hand.get(s["item_code"], Decimal(0)) or self.demand_before(
            s["item_code"], self.last
        ):
            self.bad("P-MAN-2: the stock does not cover the request")
        line_item = {(ln["po_no"], ln["line_no"]): ln for ln in self.h["po_line"]}
        opened = [
            x
            for x in self.f["open_po_arrival"]
            if line_item[(x["po_no"], x["po_line_no"])]["item_code"] == a["item_code"]
        ]
        if (
            len(opened) != 1
            or Decimal(opened[0]["qty_received"]) < Decimal(a["qty"])
            or opened[0]["arrive_on"] > a["need_by"]
        ):
            self.bad("P-MAN-3: no open order of the cutoff covers the request by its need-by date")
        else:
            asked = next(p["created_at"][:10] for p in self.h["po"] if p["no"] == opened[0]["po_no"])
            if (day_of(a["date"]) - day_of(asked)).days <= int(
                self.policy["duplicate_window_days"]
            ) or self.on_hand.get(a["item_code"]):
                self.bad("P-MAN-3: the open order's request is within the duplicate window, or stock covers it")
        for pid, r in (
            ("P-MAN-1", g),
            ("P-MAN-2", s),
            ("P-MAN-3", a),
            ("P-MAN-4", kinds["unusual_qty"]),
            ("P-MAN-5", kinds["unusual_price"]),
        ):
            if self.planted.get(pid, {}).get("refs") != case_key("manual", r["ref"]):
                self.bad(f"{pid}: planted.csv does not name {r['ref']}")
            self.expect(pid, "go" if pid == "P-MAN-1" else "need_check_flag")

    # -- the edge cases of E-RP1-4 --

    def demand_rows(self, item: str) -> list[tuple[date, dict[str, str]]]:
        """Every row of the window's exports (P-RESEND-1's day left out) and typed-in requests that asks for an item."""
        rows = [
            (d, r)
            for d, f in self.exports.items()
            if d != self.resend_day()
            for n in PURCHASE_DEMAND
            for r in f.get(n, [])
            if r["item_code"] == item
        ]
        return rows + [(day_of(r["date"]), r) for r in self.f["manual_request"] if r["item_code"] == item]

    def held(self, item: str) -> Decimal:
        return sum(
            (Decimal(h["qty"]) for h in read(self.out / "history" / "stock_held.csv") if h["item_code"] == item),
            Decimal(0),
        )

    def stock_cases(self) -> None:
        """E-RP1: each kit's part is asked for only by its planted production orders, with the stock, held stock and
        open supply its case needs; the reorder items sit at and one above their reorder point with nothing else."""
        combine = int(self.policy["combine_window_days"])
        bom = {r["product_code"]: r["item_code"] for r in read(self.out / "inputs" / "bom.csv")}
        line_item = {(ln["po_no"], ln["line_no"]): ln for ln in self.h["po_line"]}
        for pid, kit, release, orders in self.p["stock"]:
            item = bom[kit]
            rows = self.demand_rows(item)
            need = [Decimal(q) for _, q in orders]
            if (
                {d for d, _ in rows} != {day_of(release)}
                or len(rows) != len(orders)
                or sorted(Decimal(r["qty"]) for _, r in rows) != sorted(need)
            ):
                self.bad(f"{pid}: {item} is asked for by more than the planted orders")
            stock, held = self.on_hand.get(item, Decimal(0)), self.held(item)
            opened = [
                a for a in self.f["open_po_arrival"] if line_item[(a["po_no"], a["po_line_no"])]["item_code"] == item
            ]
            gaps = [(day_of(b[0]) - day_of(a[0])).days for a, b in zip(orders, orders[1:], strict=False)]
            ok = {
                "P-STK-1": stock == sum(need) and not held and not opened,
                "P-STK-2": stock + 1 == sum(need) and not held and not opened,
                "P-STK-3": not stock and not held and not opened and gaps == [combine],
                "P-STK-4": not stock and not held and not opened and gaps == [combine + 1],
                "P-STK-5": not stock and held >= sum(need) and not opened,
                "P-STK-6": not stock and not held and len(opened) == 1 and Decimal(opened[0]["qty_received"]) >= sum(need)
                and opened[0]["arrive_on"] > orders[0][0]
                and line_item[(opened[0]["po_no"], opened[0]["po_line_no"])]["promised_date"] > orders[0][0],
            }[pid]  # fmt: skip
            if not ok:
                self.bad(f"{pid}: the stock, held stock or open supply of {item} is not what the case needs")
            self.expect(pid, "go")
        plan = {r["item_code"]: r for r in self.m["item_location"]}
        for (pid, item), above in zip(self.p["reorder"], (0, 1), strict=True):
            point = Decimal(plan[item]["reorder_point"])
            if (
                plan[item]["reorder_policy"] != "minmax"
                or self.on_hand.get(item) != point + above
                or self.demand_rows(item)
                or self.held(item)
            ):
                self.bad(f"{pid}: {item} is not {above} above its reorder point with nothing else asking for it")
            if any(r["item_code"] == item for r in self.f["stock_issue"]):
                self.bad(f"{pid}: {item} is issued in the window")
            self.expect(pid, "go")

    def on_time(self, supplier: str) -> Fraction:
        """A supplier's deliveries in the history on or before the promised day, over all its deliveries."""
        heads = {p["no"] for p in self.h["po"] if p["supplier_code"] == supplier}
        promised = {ln["po_no"]: ln["promised_date"] for ln in self.h["po_line"] if ln["po_no"] in heads}
        gates = [
            (g["gate_entry_at"][:10], promised[g["po_no"]])
            for g in read(self.out / "history" / "goods_receipt.csv")
            if g["po_no"] in heads
        ]
        return Fraction(sum(1 for got, due in gates if got <= due), len(gates)) if gates else Fraction(0)

    def last_order(self, item: str, before: date) -> dict[str, str] | None:
        lines = {ln["po_no"] for ln in self.h["po_line"] if ln["item_code"] == item}
        heads = [p for p in self.h["po"] if p["no"] in lines and p["created_at"][:10] < iso(before)]
        return max(heads, key=lambda p: p["created_at"]) if heads else None

    def route_cases(self) -> None:
        """E-RP3: each route case's facts, from the history and the window's files."""
        p, below = self.p, Decimal(self.policy["reorder_line_below"])
        price = {
            (r["supplier_code"], r["item_code"]): Decimal(r["price"])
            for r in self.m["price_record"]
            if not r["contract_code"]
        }

        def one(pid: str) -> tuple[date, dict[str, str]]:
            ((day, row),) = self.lines_of(pid)
            if len(self.demand_rows(row["item_code"])) != 1:
                self.bad(f"{pid}: {row['item_code']} is asked for by more than the case")
            return day, row

        s = p["single"]
        day, row = one(s["id"])
        marks = [
            json.loads(e["payload"])
            for e in self.f["events"]
            if e["kind"] == "single_source" and day_of(e["date"]) <= day
        ]
        if {"item_code": s["item"], "supplier_code": s["supplier"]} not in [
            {k: m[k] for k in ("item_code", "supplier_code")} for m in marks
        ]:
            self.bad("P-RTE-1: the item is not marked single-source before the case")
        if Decimal(row["qty"]) * price[(s["supplier"], s["item"])] > Decimal(
            self.policy["agree_above"]
        ) or self.last_order(s["item"], day):
            self.bad("P-RTE-1: above the agreement limit, or bought before")
        e = p["emergency"]
        urgent = [r for r in self.f["manual_request"] if r["item_code"] == e["item"]]
        last = self.last_order(e["item"], day_of(e["date"]))
        if (
            len(urgent) != 1
            or urgent[0]["priority"] != "urgent"
            or last is None
            or last["supplier_code"] != e["supplier"]
        ):
            self.bad("P-RTE-2: not one urgent request with a usual supplier")
        if self.on_time("SUP-012") != 1:
            self.bad(f"SUP-012 is not always on time ({self.on_time('SUP-012')})")
        for pid, _d, item, _qty, days in p["reorder_days"]:
            day, row = one(pid)
            last = self.last_order(item, day)
            if (
                last is None
                or last["supplier_code"] != "SUP-012"
                or (day - day_of(last["created_at"][:10])).days != days
            ):
                self.bad(f"{pid}: the last order of {item} is not from SUP-012 {days} days before")
            elif (
                Decimal(row["qty"]) * price[("SUP-012", item)] >= below
                or last_paid(self.h["po"], self.h["po_line"], item) != price[("SUP-012", item)]
            ):
                self.bad(f"{pid}: the line is not below Rs {below} at an unchanged price")
            self.expect(pid, "go")
        for pid, _d, item, _qty, supplier, good, total in p["on_time"]:
            day, row = one(pid)
            last = self.last_order(item, day)
            if self.on_time(supplier) != Fraction(good, total):
                self.bad(f"{pid}: {supplier} is on time {self.on_time(supplier)}, not {good}/{total}")
            if (
                last is None
                or last["supplier_code"] != supplier
                or (day - day_of(last["created_at"][:10])).days > int(self.policy["reorder_within_days"])
            ):
                self.bad(f"{pid}: {supplier} has not sold {item} within the reorder window")
            if Decimal(row["qty"]) * price[(supplier, item)] >= below:
                self.bad(f"{pid}: the line is not below Rs {below}")
            self.expect(pid, "go")
        t = p["tie"]
        day, row = one(t["id"])
        book = [
            r
            for r in self.f["quote_book"]
            if r["item_code"] == t["item"] and r["valid_from"] <= iso(day) <= r["valid_to"] and r["replies"] == "yes"
        ]
        if (len(book) != 2 or len({r["unit_price"] for r in book}) != 1 or len({r["reply_after_days"] for r in book}) != 1
                or min(book, key=lambda r: int(r["lead_days"]))["supplier_code"] != t["winner"] or len({r["lead_days"] for r in book}) != 2):  # fmt: skip
            self.bad("P-RTE-8: not two equal quotes on the same day with different deliveries")
        if self.last_order(t["item"], day):
            self.bad("P-RTE-8: a past order could make it a safe reorder")
        self.expect(t["id"], "go")
        for pid in ("P-RTE-1", "P-RTE-2"):
            self.expect(pid, "go")

    def tier_cases(self) -> None:
        """E-RP2/E-RP4: the request at the last price paid, and the POs at the lowest of at least three quotes in force
        from the requisition's day for ten days, come to the tier edges exactly; each item twice is outside the
        duplicate window."""
        for pid, _d, item, qty, what, value in self.p["tier"]:
            ((day, row),) = self.lines_of(pid)
            if what == "request":
                got = (
                    Decimal(qty) * (last_paid(self.h["po"], self.h["po_line"], item, iso(day)) or Decimal(0))
                ).quantize(Decimal("0.01"))
                self.expect(pid, "over_limit_request")
            else:
                lowest = []
                for k in range(11):
                    on = iso(day + timedelta(days=k))
                    book = [
                        r
                        for r in self.f["quote_book"]
                        if r["item_code"] == item and r["valid_from"] <= on <= r["valid_to"] and r["replies"] == "yes"
                    ]
                    if len(book) < 3:
                        self.bad(f"{pid}: fewer than three quotes for {item} on {on}")
                        return
                    best = min(book, key=lambda r: Decimal(r["unit_price"]))
                    lowest.append((best["supplier_code"], best["unit_price"]))
                if len(set(lowest)) != 1:
                    self.bad(f"{pid}: the lowest quote changes within ten days of the requisition")
                got = po_total(
                    Decimal(qty),
                    Decimal(lowest[0][1]),
                    Decimal(self.items[item]["gst_rate_after"]),
                    self.supplier_state(lowest[0][0]) == self.m["location"][0]["state_code"],
                )[3]
                self.expect(pid, "over_limit_po")
            if got != Decimal(value):
                self.bad(f"{pid}: comes to Rs {got}, not {value}")

    def supplier_state(self, code: str) -> str:
        return next(s["state_code"] for s in self.m["supplier"] if s["code"] == code)

    def contracts(self) -> None:
        """Every contract keeps room for all the window could ask of it at its prices."""
        head = {p["no"]: p for p in self.h["po"]}
        for c in self.m["contract"]:
            used = sum((Decimal(ln["qty"]) * Decimal(ln["unit_price"]) for ln in self.h["po_line"]
                        if head[ln["po_no"]]["contract_code"] == c["code"]), Decimal(0))  # fmt: skip
            for files in self.exports.values():
                for name in PURCHASE_DEMAND:
                    for r in files.get(name, []):
                        code, price = self.contract.get(r["item_code"], ("", Decimal(0)))
                        if code == c["code"]:
                            used += Decimal(r["qty"]) * price
            if used > Decimal(c["max_value"]):
                self.bad(f"{c['code']}: the history and the window could use Rs {used:.2f} of its Rs {c['max_value']}")

    def hash(self) -> None:
        manifest = json.loads((self.out / "manifest.json").read_text(encoding="utf-8"))
        if manifest.get("dataset_hash") != dataset_hash(self.out):
            self.bad("manifest.json's dataset_hash is not the hash of the files")

    def again(self) -> None:
        """Two runs of the generator write the same bytes."""
        with tempfile.TemporaryDirectory() as tmp:
            copy_ = Path(tmp) / "again"
            build(self.profile, copy_)
            mine = {p.relative_to(self.out).as_posix() for p in self.out.rglob("*") if p.is_file()}
            theirs = {p.relative_to(copy_).as_posix() for p in copy_.rglob("*") if p.is_file()}
            if mine != theirs:
                self.bad(f"a second run writes other files: {sorted(mine ^ theirs)[:5]}")
            for rel in sorted(mine & theirs):
                if (self.out / rel).read_bytes() != (copy_ / rel).read_bytes():
                    self.bad(f"a second run writes {rel} differently")


def problems(out: Path, profile: Any, rebuild: bool = False) -> list[str]:
    """What is wrong with a replay dataset; with rebuild, also that a second run writes the same bytes."""
    if not (out / "replay").is_dir():
        return [f"{out} has no replay folder"]
    return Checker(out, profile).run(rebuild)
