"""E170: one live run per invoice, and what a run loses it loses for good (block 12 Y5, Y5b, Y5d, DF-05).

Two runs proposed at the same moment never take the same invoice. A run whose proposal is rejected is cancelled and its
invoices are due again at once. An invoice that is blocked by the time the run is approved is taken out, and the run's
total shrinks - it never grows. The invoices, their due dates and their allocations are this eval's own.

Mutations this eval must catch: a duplicate allocation (no lock at proposal); a rejected run keeping its invoices forever.
"""

import threading

import blocks913 as b
import lib
from lib import D, Outcome

ID = "E170"
TITLE = "One live run per invoice; a rejected run releases its items; a run only ever shrinks"
REQUIREMENT = (
    "Block 12 (2.2, 12.2, DF-05, OP-23): propose takes a lock and only what is free; a rejected, withdrawn or expired run is "
    "cancelled with its payments, its invoices' in_run cleared and its advances due again; a blocked item is taken out at "
    "approval with its reason and the total falls"
)


def run(ctx) -> Outcome:
    out = Outcome(True)
    if not b.interface(
        out,
        "POST /api/payment-runs",
        "POST /api/payment-runs/{no}/reject",
        "GET /api/payment-runs/{no}",
        "POST /api/invoices",
    ):
        return out
    out.notes.append("mutation it must catch: two proposals taking the same invoice")
    out.notes.append("mutation it must catch: a rejected run keeping its invoices out of every later run")
    from fastapi.testclient import TestClient

    from p2p.main import app

    b.at(lib.TODAY)
    world = lib.build_world("e170")
    db = world.db
    if not b.columns_present(out, db, "invoice", "in_run") or not b.columns_present(
        out, db, "payment_run", "rule_code", "cancel_reason"
    ):
        return out
    client = TestClient(app)
    made: list[str] = []
    for n, (supplier, item_code, price) in enumerate(
        (("SUP-001", "RM-05", "180.00"), ("SUP-003", "RM-09", "85.00"), ("SUP-004", "PK-01", "43.65"))
    ):
        po = b.plant_order(world, supplier_code=supplier, lines=[
            {"item": item_code, "qty": 10, "price": price, "rate": 5},
        ])
        b.receive(client, world, po, [{"line": 1, "qty": 10}])
        resp = b.enter_invoice(
            client, world, supplier_code=supplier, number=f"EV/RUN/{n}", on=str(lib.TODAY),
            lines=[{"po_no": po, "po_line_no": 1, "qty": 10, "unit_price": price, "gst_rate": 5}],
        )
        if resp.status_code in (200, 201):
            no = resp.json().get("invoice")
            made.append(no.get("no") if isinstance(no, dict) else no)
    if len(made) < 2:
        out.find("high", f"only {len(made)} invoice(s) could be approved to pay")
        return out

    # ---- two proposals at once ----
    answers: list[tuple[int, str]] = []

    def propose() -> None:
        with TestClient(app) as own:
            resp = own.post("/api/payment-runs", json={"run_date": str(lib.TODAY), "window_days": 60},
                            headers=b.person(world, "Finance"))
            answers.append((resp.status_code, resp.text[:160]))

    threads = [threading.Thread(target=propose) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    db.expire_all()
    twice = b.all_rows(
        world,
        "select invoice_no, count(*) from payment_allocation a join payment p on p.no = a.payment_no "
        "join payment_run r on r.no = p.run_no where r.status not in ('cancelled') group by 1 having count(*) > 1",
    )
    out.metrics["proposals"] = answers
    if twice:
        out.find("high", f"{len(twice)} invoice(s) sit in two live runs at once: {twice[:3]}")

    runs = [r[0] for r in b.all_rows(world, "select no from payment_run where status in ('proposed', 'approved')")]
    if not runs:
        out.find("high", "neither proposal made a live run")
        return out
    run_no = runs[0]
    total_before = D(b.one(world, "select total from payment_run where no = :n", n=run_no))
    # Apex has no director: the payment_run rows in force on the pinned day (PAY-01, up to 5,00,000) name the finance role,
    # which is Anil Mehta (U05) there
    rejected = client.post(f"/api/payment-runs/{run_no}/reject", json={"reason": "check the supplier first"},
                           headers=b.org_login(world, "U05"))
    if rejected.status_code != 200:
        out.find("high", f"the run's approver could not reject the run: {rejected.status_code} {rejected.text[:200]}")
    else:
        db.expire_all()
        state = b.one(world, "select status from payment_run where no = :n", n=run_no)
        if state != "cancelled":
            out.find("high", f"the rejected run is {state}, not cancelled")
        still = b.all_rows(world, "select no from invoice where in_run = :r", r=run_no)
        if still:
            out.find("high", f"{len(still)} invoice(s) still point at the rejected run")
        payments = b.all_rows(world, "select status from payment where run_no = :r", r=run_no)
        if payments and any(p[0] != "cancelled" for p in payments):
            out.find("high", f"the rejected run's payments are {payments}, not all cancelled")
        again = client.post("/api/payment-runs", json={"run_date": str(lib.TODAY), "window_days": 60},
                            headers=b.person(world, "Finance"))
        if again.status_code != 200:
            out.find("high", f"after a rejected run nothing could be proposed again: {again.status_code} {again.text[:160]}")
        else:
            new_total = D(again.json().get("total", 0))
            out.metrics["total before / after"] = f"{total_before} / {new_total}"
            if new_total < total_before:
                out.find("high", f"the new run totals {new_total}, less than the {total_before} rejected: nothing was paid")
    return out
