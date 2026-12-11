"""E182: the accounting export's vouchers balance, name the right ledgers, and a document is in one final (block 13 R8, 2.6).

A purchase invoice is booked: Dr the line's own ledger with the taxable value, Dr each GST input head, Cr the payable on the
MSME ledger for a micro supplier or the other ledger, and TDS to its own ledger. Every voucher balances to the paisa; the
file's totals per ledger equal this eval's own; the final export downloads byte for byte; and no document is in two finals.

Mutations this eval must catch: tax at source left inside the payable; a settled payment exported in two months.
"""

import csv
import io
from datetime import date

import blocks913 as b
import lib
from lib import D, Outcome

ID = "E182"
TITLE = "Every accounting voucher balances, to the right ledger, and a document is in one final export"
REQUIREMENT = (
    "Block 13 (2.6, R8, OP-20 to OP-22): vouchers from formulas only, each balancing to the paisa or the export stops; "
    "ledgers from ledger_map in force with each line's own GL; MSME payables apart; the final file is kept and identical"
)


def run(ctx) -> Outcome:
    out = Outcome(True)
    if not b.interface(out, "GET /api/close/exports/{period}", "GET /api/close/periods/{period}"):
        return out
    out.notes.append("mutation it must catch: tax at source left inside the payable")
    out.notes.append("mutation it must catch: one document exported in two months")
    from fastapi.testclient import TestClient

    from p2p.main import app

    b.at(date(2026, 11, 30))
    world = lib.build_world("e182")
    db = world.db
    if not b.table_exists(db, "ledger_map"):
        out.find("high", "the ledger_map table is missing (migration 0200)")
        return out
    client = TestClient(app)
    mapping = {r[0]: r[1] for r in b.all_rows(world, "select purpose, gl_code from ledger_map")}
    if not mapping:
        out.find("high", "ledger_map has no rows (block 13's data step)")
        return out
    sup = b.supplier("SUP-002")
    po = b.plant_order(world, supplier_code="SUP-002", lines=[
        {"item": "RM-07", "qty": 100, "price": "95.00", "rate": 18},
    ])
    received = b.receive(client, world, po, [{"line": 1, "qty": 100}])
    if received.status_code != 200:
        out.find("high", f"the receipt was refused: {received.status_code} {received.text[:160]}")
        return out
    if 1 in (received.json().get("pending_inspection") or []):
        quality = b.ensure_org_user(world, "U11", "Swati Patil", "Quality")
        b.ensure_role(world, "Quality", "grn.inspect", "stock.view")
        accepted = b.inspect(
            client, world, received.json()["receipt"], [{"line": 1, "qty": 100}], headers=quality
        )
        if accepted.status_code != 200:
            out.find("high", f"the inspection was refused: {accepted.status_code} {accepted.text[:160]}")
            return out
    inv = b.enter_invoice(
        client, world, supplier_code="SUP-002", number="GJB/2627/0812", on="2026-11-20",
        lines=[{"po_no": po, "po_line_no": 1, "qty": 100, "unit_price": "95.00", "gst_rate": 18}],
    )
    if inv.status_code not in (200, 201):
        out.find("high", f"the invoice was refused: {inv.status_code} {inv.text[:160]}")
        return out
    db.expire_all()
    no = (inv.json().get("invoice") or {})
    no = no.get("no") if isinstance(no, dict) else no
    taxable = D(b.one(world, "select taxable from invoice where no = :n", n=no))
    igst = D(b.one(world, "select igst from invoice where no = :n", n=no))
    tds = D(b.one(world, "select coalesce(tds_amount, 0) from invoice where no = :n", n=no)) if "tds_amount" in b.table_columns(db, "invoice") else D(0)
    b.at(date(2026, 12, 3))
    if not b.accept_open_checks(out, client, world, "2026-11"):  # the close rule of 11 Dec
        return out
    closed = client.post("/api/close/periods/2026-11/close", json={"reason": "November closed"},
                         headers=b.person(world, "Finance"))
    if closed.status_code != 200:
        out.find("high", f"November could not be closed: {closed.status_code} {closed.text[:200]}")
        return out
    final = client.get("/api/close/exports/2026-11?kind=final", headers=b.person(world, "Finance"))
    if final.status_code != 200:
        out.find("high", f"the final export answered {final.status_code} {final.text[:160]}")
        return out
    rows_ = list(csv.DictReader(io.StringIO(final.text)))
    out.metrics["vouchers / rows"] = f"{len({r.get('voucher_no') for r in rows_})} / {len(rows_)}"
    unbalanced = []
    bals: dict[str, D] = {}
    for r in rows_:
        key = r.get("voucher_no") or ""
        bals[key] = bals.get(key, D(0)) + D(r.get("debit") or 0) - D(r.get("credit") or 0)
    for key, left in bals.items():
        if left != D(0):
            unbalanced.append(f"{key}: {left}")
    if unbalanced:
        out.find("high", f"{len(unbalanced)} voucher(s) do not balance; first: {unbalanced[:3]}")
    payables = mapping.get("payable_msme" if sup["msme_category"] in ("micro", "small") else "payable_other")
    payable = sum((D(r["credit"]) for r in rows_ if r.get("ledger_code") == payables), D(0))
    gross = D(b.one(world, "select total from invoice where no = :n", n=no))
    out.metrics["payable / gross / taxable / IGST / TDS"] = f"{payable} / {gross} / {taxable} / {igst} / {tds}"
    if payable != gross - tds:
        out.find(
            "high",
            f"the payable is {payable}; the invoice's {gross} less tax at source {tds} is due "
            "(the taxable and each GST head have their own debit)",
        )
    gst = sum((D(r["debit"]) for r in rows_ if r.get("ledger_code") == mapping.get("gst_input_igst")), D(0))
    if gst != igst:
        out.find("high", f"the IGST input is {gst}; the invoice's is {igst}")
    if tds:
        booked = sum((D(r["credit"]) for r in rows_ if r.get("ledger_code") == mapping.get("tds_payable")), D(0))
        if booked != tds:
            out.find("high", f"tax at source of {booked} is booked; {tds} is due")
    again = client.get("/api/close/exports/2026-11?kind=final", headers=b.person(world, "Finance"))
    if again.status_code == 200 and again.content != final.content:
        out.find("high", "the final export changed between two downloads")
    exported = [r[0] for r in b.all_rows(world, "select doc_no from accounting_export_doc where doc_no = :n", n=no)]
    if len(exported) != 1:
        out.find("high", f"the invoice is recorded in {len(exported)} final exports; one is due")
    return out
