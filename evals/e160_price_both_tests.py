"""E160: a price passes only within the percent AND the rupees (block 11 11.1, task 3.1, DF-12, D-17).

The tolerance in the dataset is 2.00% and 500.00 per line, so the oracle here is the rule of the spec written out: a line
is within only when the difference per unit is at most 2% of the order price *and* the difference on the line is at most
500.00, both inclusive; one paisa over either is a block. Four invoices on the same 200 NOS line: 224.40 (exactly 2%, 44.00
on the line) is within; 224.41 is one paisa over the percent; 270.00 is exactly the rupee limit on the line but 22.7% over
per unit, so it blocks - the "or" rule would let it through.

Mutations this eval must catch: the "% or Rs" rule; the percent limit rounded to paise before the comparison.
"""

import blocks913 as b
import lib
from decimal import Decimal
from lib import D, Outcome

ID = "E160"
TITLE = "A price passes only within both the percent and the rupees"
REQUIREMENT = (
    "Block 11 (3.1, DF-12, D-17): per line, diff = unit price less the order price; within only when diff <= price x 2% "
    "and diff x qty <= Rs 500.00, both inclusive; every line keeps its variance; the percent-or-rupees rule is gone"
)


def verdict(order_price: Decimal, qty: Decimal, invoice_price: Decimal, pct: Decimal, absolute: Decimal) -> tuple[str, Decimal]:
    diff = invoice_price - order_price
    if diff <= 0:
        return "within", D(0)
    variance = b.paise(diff * qty)
    within = diff <= order_price * pct / 100 and diff * qty <= absolute
    return ("within" if within else "blocked"), variance


def run(ctx) -> Outcome:
    out = Outcome(True)
    pct = b.tolerance("price_pct")
    absolute = b.tolerance("price_abs")
    order_price, qty = D("220.00"), D(10)
    cases = [
        ("exactly 2%", D("224.40"), "within"),
        ("one paisa over the percent", D("224.41"), "blocked"),
        ("the rupee limit on the line, far over the percent", D("270.00"), "blocked"),
    ]
    expected = {label: verdict(order_price, qty, price, pct, absolute) for label, price, _ in cases}
    out.metrics["tolerance in force"] = f"{pct}% and Rs {absolute}"
    out.metrics["oracle"] = {k: (v[0], str(v[1])) for k, v in expected.items()}
    if expected["exactly 2%"][0] != "within" or expected["exactly 2%"][1] != D("44.00"):
        out.find("high", f"this eval's own rule does not give the spec's 44.00: {expected}")
    if not b.interface(out, "POST /api/purchase-orders/{no}/receive", "POST /api/invoices", "GET /api/invoices/{no}"):
        return out
    out.notes.append("mutation it must catch: the percent or the rupees alone lets a line through")
    out.notes.append("mutation it must catch: the percent limit rounded to paise before comparing")
    from fastapi.testclient import TestClient

    from p2p.main import app

    b.at(lib.TODAY)
    world = lib.build_world("e160")
    db = world.db
    if not b.columns_present(out, db, "match_result", "reasons", "variance_value", "rules"):
        return out
    client = TestClient(app)
    po = b.plant_order(world, supplier_code="SUP-001", lines=[
        {"item": "RM-03", "qty": 200, "price": "220.00", "rate": 5},
    ])
    got = b.receive(client, world, po, [{"line": 1, "qty": 200}])
    if got.status_code != 200:
        out.find("high", f"the receipt was refused: {got.status_code} {got.text[:160]}")
        return out

    wrong: list[str] = []
    for n, (label, price, _) in enumerate(cases):
        resp = b.enter_invoice(
            client, world, supplier_code="SUP-001", number=f"DCC/2612/03{n:02d}", on=str(lib.TODAY),
            lines=[{"po_no": po, "po_line_no": 1, "qty": str(qty), "unit_price": str(price), "gst_rate": 5}],
        )
        if resp.status_code not in (200, 201):
            wrong.append(f"{label}: the invoice was refused {resp.status_code} {resp.text[:120]}")
            continue
        no = resp.json().get("invoice")
        no = no.get("no") if isinstance(no, dict) else no
        db.expire_all()
        row = b.all_rows(
            world,
            "select status, payment_block from invoice where no = :n",
            n=no,
        )[0]
        reasons = [
            r[0]
            for r in b.all_rows(world, "select reasons from match_result where invoice_no = :n", n=no)
            if r[0]
        ]
        flat = [x for group in reasons for x in (group or [])]
        variance = b.one(world, "select variance_value from match_result where invoice_no = :n and invoice_line_no = 1", n=no)
        want_status, want_variance = expected[label]
        got_status = "blocked" if row[0] == "blocked" else "within"
        if got_status != want_status or ("price_variance" in flat) != (want_status == "blocked"):
            wrong.append(f"{label}: {row[0]} with {flat}, oracle {want_status}")
        if want_status == "blocked" and D(variance or 0) != want_variance:
            wrong.append(f"{label}: variance {variance}, oracle {want_variance}")
        if want_status == "within" and D(variance or 0) != want_variance:
            wrong.append(f"{label}: variance {variance}, oracle {want_variance}")
        rules = b.one(world, "select rules from match_result where invoice_no = :n and invoice_line_no = 1", n=no)
        if int(rules or 0) != 2:
            wrong.append(f"{label}: judged under match rules {rules}, not 2")
    out.metrics["cases checked"] = len(cases)
    if wrong:
        out.find("high", f"{len(wrong)} line(s) judged differently from the both-tests rule; first: {wrong[0]}")
    return out
