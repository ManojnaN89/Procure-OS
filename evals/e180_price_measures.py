"""E180: purchase price variance, contract variance, market gap and savings are four lists, never one sum (block 13 PV1, D47, DF-29).

An invoice of 120 NOS at 222.20 against a contract price of 220.00 gives 264.00 of accounting PPV (against the standard
price in force on the recognition date) and 264.00 of contract variance (against the contract version on the order line).
The saving is not the first quote any more: it is the request's estimate less the price actually paid, and the market gap
is evidence only. Each keeps its own reference so it stays reproducible.

Mutations this eval must catch: PPV against today's standard instead of the version in force; a saving made from the first
quote.
"""

import blocks913 as b
import lib
from lib import D, Outcome

ID = "E180"
TITLE = "PPV, contract variance, market gap and saving are kept apart, each with its own reference"
REQUIREMENT = (
    "Block 13 (13.2, 13.3, R6, D47, DF-29, OP-12 to OP-16): qty x (actual - reference) per measure at its recognition "
    "point; the standard version in force and the contract version recorded; five labelled lists, no single sum"
)


def run(ctx) -> Outcome:
    out = Outcome(True)
    variance = b.paise((D("222.20") - D("220.00")) * 120)
    out.metrics["the line's variance"] = str(variance)
    if variance != D("264.00"):
        out.find("high", "this eval's own variance is wrong")
        return out
    if not b.interface(out, "GET /api/prices/measures", "GET /api/prices/standard"):
        return out
    out.notes.append("mutation it must catch: PPV against the standard price of the day, not the version in force")
    out.notes.append("mutation it must catch: a saving measured from the first quote")
    from fastapi.testclient import TestClient

    from p2p.main import app

    b.at(lib.TODAY)
    world = lib.build_world("e180")
    db = world.db
    if not b.table_exists(db, "price_measure"):
        out.find("high", "the price_measure table is missing (migration 0200)")
        return out
    client = TestClient(app)
    po = b.plant_order(world, supplier_code="SUP-001", lines=[
        {"item": "RM-03", "qty": 200, "price": "220.00", "rate": 5},
    ])
    b.receive(client, world, po, [{"line": 1, "qty": 200}])
    inv = b.enter_invoice(
        client, world, supplier_code="SUP-001", number="DCC/2612/0303", on=str(lib.TODAY),
        lines=[{"po_no": po, "po_line_no": 1, "qty": 120, "unit_price": "222.20", "gst_rate": 5}],
    )
    if inv.status_code not in (200, 201):
        out.find("high", f"the invoice was refused: {inv.status_code} {inv.text[:160]}")
        return out
    no = inv.json().get("invoice")
    no = no.get("no") if isinstance(no, dict) else no
    rows = b.all_rows(
        world, "select measure, qty, unit_price, reference_price, amount, reference from price_measure order by id"
    )
    out.metrics["measures recorded"] = [str(r[:5]) for r in rows]
    by = {r[0]: r for r in rows}
    if "ppv" not in by:
        out.find("high", "booking the invoice recorded no purchase price variance")
    else:
        row = by["ppv"]
        if D(row[4] or 0) != variance:
            out.find("high", f"PPV is {row[4]}; 120 x (222.20 - 220.00) = {variance} is due")
        if not row[5]:
            out.find("high", "the PPV row names no standard version, so it cannot be reproduced")
    if "contract_variance" in by and D(by["contract_variance"][4] or 0) != variance:
        out.find("high", f"contract variance is {by['contract_variance'][4]}; {variance} is due")
    listed = client.get("/api/prices/measures", headers=b.person(world, "Finance"))
    if listed.status_code != 200:
        out.find("high", f"the measures list answered {listed.status_code}")
    else:
        body = listed.json()
        for name in ("ppv", "contract_variance", "market_gap", "saving_potential", "saving_realised"):
            if name not in body:
                out.find("high", f"the `{name}` measure has no list of its own")
        if "total" in body and isinstance(body.get("total"), (int, float, str)):
            out.find("high", "the endpoint returns one total instead of five labelled lists")
    out.metrics["invoice measured"] = no
    return out
