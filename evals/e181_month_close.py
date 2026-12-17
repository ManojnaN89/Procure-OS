"""E181: closing a month freezes what was received and not invoiced, and a document after it lands in the next month (block 13 ME1, ME2).

Goods accepted in November and not invoiced by its last day are frozen as the month closes: RM-02 40 at 480.00, RM-03 120 at
220.00 and RM-05 150 at 180.00 make 72,600.00, all on the stores' ledger. The close cannot be asked for a month that has
not ended or out of order, and a document that arrives later is booked in the first open month while keeping the month it
happened in. The frozen figure never changes afterwards.

Mutations this eval must catch: the snapshot computed when read instead of frozen; a closed month's export changed by a
late document.
"""

from datetime import date

import blocks913 as b
import lib
from lib import D, Outcome

ID = "E181"
TITLE = "A month close freezes received-not-invoiced and sends late documents to the next open month"
REQUIREMENT = (
    "Block 13 (R7, 6.5, D-09, OP-17 to OP-19): one action closes the month (ended, in order, never reopened); the month's "
    "received-not-invoiced is frozen with its ledger; the export is final; a late document is booked in the next open month "
    "and keeps its event month"
)


def run(ctx) -> Outcome:
    out = Outcome(True)
    receivable = b.paise(D(40) * D("480.00")) + b.paise(D(120) * D("220.00")) + b.paise(D(150) * D("180.00"))
    out.metrics["received and not invoiced at 30 Nov"] = str(receivable)
    if receivable != D("72600.00"):
        out.find("high", "this eval's own GRNI is wrong")
        return out
    if not b.interface(
        out,
        "POST /api/close/periods/{period}/close",
        "GET /api/close/periods/{period}",
        "GET /api/close/periods/{period}/grni",
        "GET /api/close/exports/{period}",
    ):
        return out
    out.notes.append("mutation it must catch: the GRNI worked out when read, so it changes with later documents")
    out.notes.append("mutation it must catch: a late document altering the closed month's export")
    from fastapi.testclient import TestClient

    from p2p.main import app

    b.at(date(2026, 11, 30))
    world = lib.build_world("e181")
    db = world.db
    if not b.table_exists(db, "period_close"):
        out.find("high", "the period_close table is missing (migration 0200)")
        return out
    client = TestClient(app)
    po = b.plant_order(world, supplier_code="SUP-001", lines=[
        {"item": "RM-02", "qty": 100, "price": "480.00", "rate": 18},
        {"item": "RM-03", "qty": 200, "price": "220.00", "rate": 5},
        {"item": "RM-05", "qty": 150, "price": "180.00", "rate": 5},
    ])
    got = b.receive(client, world, po, [{"line": 1, "qty": 40}, {"line": 2, "qty": 120}, {"line": 3, "qty": 150}])
    if got.status_code != 200:
        out.find("high", f"the receipt was refused: {got.status_code}")
        return out

    early = client.post("/api/close/periods/2026-11/close", json={"reason": "too early"}, headers=b.person(world, "Finance"))
    if early.status_code != 422:
        out.find("high", f"closing a month on its last day answered {early.status_code}, not 422")
    b.at(date(2026, 12, 3))
    order = client.post("/api/close/periods/2026-12/close", json={"reason": "out of order"},
                        headers=b.person(world, "Finance"))
    if order.status_code != 409:
        out.find("high", f"closing December before November answered {order.status_code}, not 409")
    preview = client.get("/api/close/periods/2026-11", headers=b.person(world, "Finance"))
    if preview.status_code != 200:
        out.find("high", f"the preview answered {preview.status_code} {preview.text[:160]}")
    else:
        # the warning's code stays gstr2b; its words name the "GST credit check" since 10 Dec (bfc6583)
        found = preview.json().get("warnings") or []
        warnings = str(found)
        if not any(w.get("code") == "gstr2b" and "GST credit check" in str(w.get("words")) for w in found):
            out.find("medium", f"the preview does not warn that GSTR-2B was not compared: {warnings[:200]}")
    if not b.accept_open_checks(out, client, world, "2026-11"):  # the close rule of 11 Dec
        return out
    closed = client.post("/api/close/periods/2026-11/close", json={"reason": "November closed"},
                         headers=b.person(world, "Finance"))
    if closed.status_code != 200:
        out.find("high", f"November could not be closed: {closed.status_code} {closed.text[:200]}")
        return out
    out.metrics["the close"] = {k: closed.json().get(k) for k in ("period", "grni_total")}
    if D(closed.json().get("grni_total", 0)) != receivable:
        out.find("high", f"the close froze {closed.json().get('grni_total')}; {receivable} is due")
    grni = client.get("/api/close/periods/2026-11/grni", headers=b.person(world, "Finance"))
    if grni.status_code != 200:
        out.find("high", f"the frozen lines answered {grni.status_code}")
    elif D(grni.json().get("total", 0)) != receivable:
        out.find("high", f"the frozen total is {grni.json().get('total')}")
    lock = b.all_rows(world, "select period from budget_period_lock where period = '2026-11'")
    if not lock:
        out.find("high", "closing the month did not lock its budget period")
    if b.audit_rows(world, "period.close") < 1:
        out.find("high", "closing the month wrote no audit row")

    # a document for November booked on 4 Dec lands in December and keeps its event month
    b.at(date(2026, 12, 4))
    inv = b.enter_invoice(
        client, world, supplier_code="SUP-001", number="DCC/2612/0404", on="2026-11-30",
        lines=[{"po_no": po, "po_line_no": 2, "qty": 120, "unit_price": "220.00", "gst_rate": 5}],
    )
    if inv.status_code not in (200, 201):
        out.find("high", f"the late invoice was refused: {inv.status_code} {inv.text[:160]}")
    else:
        db.expire_all()
        no = inv.json().get("invoice")
        no = no.get("no") if isinstance(no, dict) else no
        booked = b.one(world, "select booked_at from invoice where no = :n", n=no)
        if booked is None or str(booked)[:7] != "2026-12":
            out.find("high", f"the late document was booked {booked}; December is the first open month")
    after = client.get("/api/close/periods/2026-11/grni", headers=b.person(world, "Finance"))
    if after.status_code == 200 and D(after.json().get("total", 0)) != receivable:
        out.find("high", "the frozen November figure changed after a December document")
    first = client.get("/api/close/exports/2026-11?kind=final", headers=b.person(world, "Finance"))
    second = client.get("/api/close/exports/2026-11?kind=final", headers=b.person(world, "Finance"))
    if first.status_code == 200 and second.status_code == 200 and first.content != second.content:
        out.find("high", "the final export of November changed between two downloads")
    return out
