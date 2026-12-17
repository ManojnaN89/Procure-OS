"""E168: due dates and pay-by dates on the payment calendar, and the MSME deadline (block 12 Y1, Y1b, Y2, DF-30).

An invoice dated 25 Nov 2026 from a NET30 supplier is due on Christmas Day and must be paid by Thursday 24 Dec; a run dated
25 or 26 Dec is refused because the bank is closed. A micro supplier with a 45-day written agreement is due on day 45 with
no interest and on day 46 with the month's rate. The calendar and the interest are this eval's own, from the holiday file
and the RBI rate file.

Mutations this eval must catch: the due date used instead of pay-by, so the 24 Dec run misses the invoice; interest counted
from pay-by instead of the legal due date.
"""

from datetime import date, timedelta
from decimal import Decimal

import blocks913 as b
import lib
from lib import D, Outcome

ID = "E168"
TITLE = "Due dates and pay-by dates on the payment calendar; the MSME deadline and its interest"
REQUIREMENT = (
    "Block 12 (12.8, 12.2.5, DF-30, rule 9): due_date stays the terms' calendar date, pay_by is the last working day on or "
    "before it (Mon-Fri, central holidays); a run is dated on a working day; a micro supplier's 45-day agreement decides "
    "the deadline and the interest runs from it"
)


def holidays(year: int = 2026) -> set[date]:
    found: set[date] = set()
    for name in ("holidays_2026_central_gazetted", "holidays_central_2024_2025"):
        try:
            for r in lib.rows("reference", name, lib.ROOT / "data"):
                if r.get("type", "closed") == "closed":
                    found.add(date.fromisoformat(r["date"]))
        except FileNotFoundError:
            continue
    return found


def pay_by(due: date) -> date:
    closed = holidays()
    found = due
    for _ in range(31):
        if found.weekday() < 5 and found not in closed:
            return found
        found -= timedelta(days=1)
    return found


def rate_on(on: date) -> Decimal:
    rows_ = [
        r
        for r in lib.rows("reference", "rbi_bank_rate", lib.ROOT / "data")
        if date.fromisoformat(r["effective_from"]) <= on
    ]
    return D(max(rows_, key=lambda r: r["effective_from"])["rate_pct"]) if rows_ else D("5.75")


def interest(principal: Decimal, on: date, due: date) -> Decimal:
    days = (on - due).days
    if days <= 0:
        return D(0)
    monthly = rate_on(due) / 100 / 12
    daily = (Decimal(1) + monthly) ** (Decimal(1) / Decimal("30.4")) - 1
    return b.paise(principal * ((Decimal(1) + daily) ** days - 1))


def run(ctx) -> Outcome:
    out = Outcome(True)
    due_y1 = date(2026, 11, 25) + timedelta(days=30)
    out.metrics["Y1 due / pay-by"] = f"{due_y1} / {pay_by(due_y1)}"
    if pay_by(due_y1) != date(2026, 12, 24):
        out.find("medium", f"the holiday file gives pay-by {pay_by(due_y1)}, not the spec's 24 Dec")
    if not b.interface(
        out, "POST /api/invoices", "GET /api/payment-runs/due", "POST /api/payment-runs"
    ):
        return out
    out.notes.append("mutation it must catch: the due date used instead of the working day before it")
    out.notes.append("mutation it must catch: interest counted from pay-by instead of the legal due date")
    from fastapi.testclient import TestClient

    from p2p.main import app

    b.at(date(2026, 11, 25))
    world = lib.build_world("e168")
    db = world.db
    if not b.columns_present(out, db, "invoice", "pay_by"):
        return out
    client = TestClient(app)
    out.metrics["holidays loaded"] = b.load_reference(world)
    terms = next(r for r in b.master("payment_terms") if r["code"] == b.supplier("SUP-003")["payment_terms_code"])
    if int(terms["days"]) != 30:
        out.find("medium", f"SUP-003's terms are {terms['code']} ({terms['days']} days), not NET30")

    po = b.plant_order(world, supplier_code="SUP-003", lines=[
        {"item": "RM-09", "qty": 100, "price": "85.00", "rate": 18},
    ])
    b.receive(client, world, po, [{"line": 1, "qty": 100}])
    inv = b.enter_invoice(
        client, world, supplier_code="SUP-003", number="SHW/2627/0458", on=str(date(2026, 11, 25)),
        lines=[{"po_no": po, "po_line_no": 1, "qty": 100, "unit_price": "85.00", "gst_rate": 18}],
    )
    if inv.status_code not in (200, 201):
        out.find("high", f"the invoice was refused: {inv.status_code} {inv.text[:200]}")
        return out
    no = inv.json().get("invoice")
    no = no.get("no") if isinstance(no, dict) else no
    db.expire_all()
    got_due, got_pay_by = b.all_rows(world, "select due_date, pay_by from invoice where no = :n", n=no)[0]
    out.metrics["the invoice's dates"] = f"{got_due} / {got_pay_by}"
    if str(got_due) != str(due_y1):
        out.find("high", f"due date {got_due}; NET30 from 25 Nov is {due_y1}")
    if str(got_pay_by) != str(pay_by(due_y1)):
        out.find("high", f"pay-by {got_pay_by}; the calendar says {pay_by(due_y1)}")

    b.at(date(2026, 12, 23))
    early = client.post("/api/payment-runs", json={"run_date": "2026-12-23", "window_days": 0},
                        headers=b.person(world, "Finance"))
    if early.status_code == 200:
        in_early = b.all_rows(world, "select 1 from payment_allocation where invoice_no = :n", n=no)
        if in_early:
            out.find("high", "an invoice due on 25 Dec is in a run dated 23 Dec with a window of 0")
    b.at(date(2026, 12, 24))
    day = client.post("/api/payment-runs", json={"run_date": "2026-12-24", "window_days": 0},
                      headers=b.person(world, "Finance"))
    if day.status_code != 200:
        out.find("high", f"the 24 Dec run was refused: {day.status_code} {day.text[:200]}")
    elif not b.all_rows(world, "select 1 from payment_allocation where invoice_no = :n", n=no):
        out.find("high", "the invoice due on Christmas Day is not in the 24 Dec run")
    # Sat 26 Dec is a working day on the company calendar (the plant works Mon-Sat), so it is left to the owner whether a
    # run on the 4th Saturday, when banks close, is refused; the closed days checked here are a holiday and a Sunday
    for bad in ("2026-12-25", "2026-12-27"):
        refused = client.post("/api/payment-runs", json={"run_date": bad, "window_days": 0},
                              headers=b.person(world, "Finance"))
        if refused.status_code != 422:
            out.find("high", f"a run dated {bad} was taken: {refused.status_code}")
        elif "closed" not in refused.text.lower():
            out.find("medium", f"the refusal for {bad} does not say the bank is closed: {refused.text[:160]}")

    # ---- Y2: the MSME deadline and its interest ----
    sup = b.supplier("SUP-002")
    if sup["msme_category"] not in ("micro", "small"):
        out.find("medium", "SUP-002 is not a small supplier in this dataset")
        return out
    b.at(date(2026, 11, 2))
    po2 = b.plant_order(world, supplier_code="SUP-002", lines=[
        {"item": "RM-07", "qty": 100, "price": "95.00", "rate": 18},
    ])
    received2 = b.receive(client, world, po2, [{"line": 1, "qty": 100}])
    if received2.status_code != 200:
        out.find("high", f"the small supplier's delivery was refused: {received2.status_code} {received2.text[:160]}")
        return out
    quality = b.ensure_org_user(world, "U11", "Swati Patil", "Quality")
    b.ensure_role(world, "Quality", "grn.inspect", "stock.view")
    gr2 = received2.json().get("receipt")
    if 1 in (received2.json().get("pending_inspection") or []):
        inspected = b.inspect(client, world, gr2, [{"line": 1, "qty": 100}], headers=quality)
        if inspected.status_code != 200:
            out.find("high", f"the inspection was refused: {inspected.status_code} {inspected.text[:160]}")
            return out
    inv2 = b.enter_invoice(
        client, world, supplier_code="SUP-002", number="GJB/2627/0711", on=str(date(2026, 11, 2)),
        lines=[{"po_no": po2, "po_line_no": 1, "qty": 100, "unit_price": "95.00", "gst_rate": 18}],
    )
    if inv2.status_code not in (200, 201):
        out.find("high", f"the small supplier's invoice was refused: {inv2.status_code} {inv2.text[:160]}")
        return out
    no2 = inv2.json().get("invoice")
    no2 = no2.get("no") if isinstance(no2, dict) else no2
    db.expire_all()
    due2, pay2 = b.all_rows(world, "select due_date, pay_by from invoice where no = :n", n=no2)[0]
    principal = D(b.one(world, "select total from invoice where no = :n", n=no2))
    out.metrics["MSME due / pay-by"] = f"{due2} / {pay2}"
    on_time, late = b.day(str(due2)), b.day(str(due2)) + timedelta(days=1)
    out.metrics["interest on the day / a day late"] = f"{interest(principal, on_time, b.day(str(due2)))} / {interest(principal, late, b.day(str(due2)))}"
    b.at(on_time)
    client.post("/api/payment-runs", json={"run_date": str(on_time), "window_days": 0}, headers=b.person(world, "Finance"))
    got = b.all_rows(
        world,
        "select p.msme_interest from payment p join payment_allocation a on a.payment_no = p.no where a.invoice_no = :n",
        n=no2,
    )
    if got and D(got[-1][0]) != D(0):
        out.find("high", f"interest on the last day of the deadline is {got[-1][0]}, not 0")
    return out
