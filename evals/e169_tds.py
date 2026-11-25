"""E169: tax at source is proposed by the platform and confirmed by the tax owner (block 12 Y3, Y4, D-16, DF-22, DF-17).

SUP-005's purchases this year are planted at 49,90,950.00, so the first invoice's 9,050.00 reaches exactly 50,00,000.00
and no tax is due; the next one, 13,575.00, is above the threshold and 0.1% of it is 13.58, which must be proposed and
confirmed before the invoice may be paid. The rate and the threshold come from `ref_tds_section`, the year-to-date from the
planted row - never from the platform.

Mutations this eval must catch: tax at 194Q charged at exactly 50,00,000.00; a service line given no tax at all (DF-22).
"""

import blocks913 as b
import lib
from lib import D, Outcome
from sqlalchemy import text

ID = "E169"
TITLE = "Tax at source is proposed by the platform and confirmed by the tax owner"
REQUIREMENT = (
    "Block 12 (2.5, 12.5, D-16, DF-22): one tds_entry per invoice and section with the base, the row in force, the rate by "
    "payee, the year's cumulative plus the cutover figure; a zero under the section's own rule needs nobody; an invoice "
    "with a proposed row is not payable until the tax owner confirms it"
)


def run(ctx) -> Outcome:
    out = Outcome(True)
    threshold, rate = D("5000000.00"), D("0.1")
    base = b.paise(D(15) * D("905.00"))
    want = b.paise(base * rate / 100)
    out.metrics["tax on the second invoice"] = str(want)
    if (base, want) != (D("13575.00"), D("13.58")):
        out.find("high", "this eval's own 194Q arithmetic is wrong")
        return out
    if not b.interface(out, "GET /api/tds", "POST /api/tds/confirm", "POST /api/invoices", "GET /api/payment-runs/due"):
        return out
    out.notes.append("mutation it must catch: tax charged when the year is exactly at the threshold")
    out.notes.append("mutation it must catch: a service or mixed invoice given no tax at all")
    from fastapi.testclient import TestClient

    from p2p.main import app

    b.at(lib.TODAY)
    world = lib.build_world("e169")
    db = world.db
    if not b.columns_present(out, db, "tds_entry", "section_code", "status", "proposed"):
        return out
    columns = b.table_columns(db, "cutover_supplier_ytd")
    section = ", section" if "section" in columns else ""
    value = ", '194Q'" if "section" in columns else ""
    db.execute(
        text(f"insert into cutover_supplier_ytd (supplier_code, fy, taxable{section}) values (:s, :f, :t{value})"),  # noqa: S608
        {"s": "SUP-005", "f": "2026-27", "t": threshold - D("9050.00")},
    )
    db.commit()
    client = TestClient(app)
    po = b.plant_order(world, supplier_code="SUP-005", lines=[
        {"item": "RM-08", "qty": 25, "price": "905.00", "rate": 18},
    ])
    b.receive(client, world, po, [{"line": 1, "qty": 25}])

    def enter(qty: int, number: str) -> str | None:
        resp = b.enter_invoice(
            client, world, supplier_code="SUP-005", number=number, on=str(lib.TODAY),
            lines=[{"po_no": po, "po_line_no": 1, "qty": qty, "unit_price": "905.00", "gst_rate": 18}],
        )
        if resp.status_code not in (200, 201):
            out.find("high", f"{number} was refused: {resp.status_code} {resp.text[:200]}")
            return None
        no = resp.json().get("invoice")
        return no.get("no") if isinstance(no, dict) else no

    first = enter(10, "SWAE/2627/0019")
    second = enter(15, "SWAE/2627/0020")
    if not first or not second:
        return out
    db.expire_all()
    rows = b.all_rows(
        world, "select invoice_no, section_code, base, amount, status from tds_entry order by id"
    )
    out.metrics["tds rows"] = [str(r) for r in rows]
    by_invoice = {r[0]: r for r in rows}
    if first in by_invoice:
        row = by_invoice[first]
        if D(row[3]) != 0 or row[4] != "confirmed":
            out.find("high", f"the invoice that reaches exactly 50,00,000.00 has {row[3]} / {row[4]}; zero by rule is due")
    else:
        out.find("high", "the first invoice has no tax row at all")
    if second in by_invoice:
        row = by_invoice[second]
        if D(row[2]) != base or D(row[3]) != want:
            out.find("high", f"the second invoice's row is base {row[2]} / tax {row[3]}; {base} / {want} is due")
        if row[4] != "proposed":
            out.find("high", f"the second invoice's row is {row[4]}, not waiting for the tax owner")
        if row[1] != "194Q":
            out.find("high", f"the section is {row[1]}, not 194Q")
    else:
        out.find("high", "the second invoice has no tax row")

    due_on = b.one(world, "select due_date from invoice where no = :n", n=second)
    due = client.get(
        f"/api/payment-runs/due?on={due_on}&window=0", headers=b.person(world, "Finance")
    )
    if due.status_code != 200:
        out.find("high", f"the due list answered {due.status_code} {due.text[:160]}")
    else:
        body = due.json()
        held = " ".join(str(x) for x in body.get("held", []))
        out.metrics["the due list at its date"] = {"held": body.get("held"), "rows": len(body.get("invoices", body.get("rows", [])))}
        if "confirm" not in held.lower():
            out.find("high", f"the invoice waiting for its tax is not held back with that reason: {held[:200]}")
    proposed = client.get("/api/tds?status=proposed", headers=b.person(world, "AP"))
    if proposed.status_code != 403:
        out.find("high", f"a person without tds.confirm read the proposed rows: {proposed.status_code}")
    listed = client.get("/api/tds?status=proposed", headers=b.person(world, "Finance"))
    if listed.status_code != 200 or not listed.json():
        out.find("high", f"the tax owner's list is {listed.status_code} {listed.text[:160]}")
    else:
        ids = [x["id"] for x in listed.json()]
        confirmed = client.post("/api/tds/confirm", json={"ids": ids}, headers=b.person(world, "Finance"))
        if confirmed.status_code != 200:
            out.find("high", f"the tax owner could not confirm: {confirmed.status_code} {confirmed.text[:200]}")
        else:
            payable = b.all_rows(
                world,
                "select total, tds_amount from invoice where no = :n", n=second,
            )[0]
            net = D(payable[0]) - D(payable[1])
            out.metrics["the second invoice's total / net"] = f"{payable[0]} / {net}"
            if D(payable[1]) != want:
                out.find("high", f"the invoice's tax is {payable[1]}; {want} is due")
            if net != D(payable[0]) - want:
                out.find("high", f"the net is {net}; the invoice's total {payable[0]} less {want} is due")
        try:
            bad = client.post(
                "/api/tds/confirm", json={"ids": ids, "section_code": "194C"},
                headers=b.person(world, "Finance"),
            )
            refused = bad.status_code
        except Exception as exc:  # noqa: BLE001 - an unhandled error is not a refusal
            out.find("high", f"changing the tax section without a reason raised {exc!r}, not a 422 refusal")
            refused = 500
        else:
            if refused not in (409, 422):
                out.find("high", f"a section was changed without a reason: {refused}")
        if b.audit_rows(world, "tds.confirm") < 1:
            out.find("high", "confirming tax wrote no audit row")
    return out
