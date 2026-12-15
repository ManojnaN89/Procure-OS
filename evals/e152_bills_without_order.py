"""E152: a bill without an order is allowed only where the rule table says so (block 10 N1, N2, N3, B1/B2, D-14).

Sahyadri's internet bill (UTL, 15,000.00 at 18%) and the chartered accountant's fee (PRF, 75,000.00 at 18%, with its
engagement letter) are entered by AP; a PRF bill without its letter, a RAW bill, a supplier not approved for the category,
a blocked supplier, a capex GL and a line that names an order line are all refused. The limit is compared on the recorded
total: a UTL bill of 42,372.88 is exactly 50,000.00 and allowed, 42,373.73 is 50,001.00 and refused.

Mutations this eval must catch: the limit compared on the taxable value instead of the total; a stocked category allowed.
"""

from datetime import date
from typing import Any

import blocks913 as b
import lib
from lib import D, Outcome

ID = "E152"
TITLE = "Bills without an order are allowed only as the rule table configures them"
REQUIREMENT = (
    "Block 10 (9a.1, D-14, 10.1): an enabled non_po_rule per category with a maximum total and a named supporting "
    "document; refusals for the category, the supplier's status and approval, the GL, the evidence and a line with an "
    "order; the limit on the total, equal allowed"
)


def run(ctx) -> Outcome:
    out = Outcome(True)
    n1 = b.line_amounts(1, "15000.00", 18, True)
    n2 = b.line_amounts(1, "75000.00", 18, True)
    b1 = b.line_amounts(1, "42372.88", 18, True)
    b2 = b.line_amounts(1, "42373.73", 18, True)
    totals = {
        "N1": n1["taxable"] + n1["cgst"] + n1["sgst"],
        "N2": n2["taxable"] + n2["cgst"] + n2["sgst"],
        "B1": b1["taxable"] + b1["cgst"] + b1["sgst"],
        "B2": b2["taxable"] + b2["cgst"] + b2["sgst"],
    }
    out.metrics["N1 / N2 / B1 / B2 totals"] = " / ".join(str(totals[k]) for k in ("N1", "N2", "B1", "B2"))
    if totals["B1"] != D("50000.00") or abs(totals["B2"] - D("50001.00")) > D("0.01"):
        out.find("high", f"this eval's own totals are wrong: {totals}")
    if not b.interface(
        out,
        "POST /api/invoices",
        "GET /api/invoices/{no}",
        "POST /api/invoices/{no}/authorise",
        "GET /api/invoices/non-po/options",
    ):
        return out
    out.notes.append("mutation it must catch: the limit compared on the taxable value")
    out.notes.append("mutation it must catch: a stocked category allowed to be billed without an order")
    from fastapi.testclient import TestClient

    from p2p.main import app

    b.at(date(2026, 11, 25))
    world = lib.build_world("e152")
    db = world.db
    if not b.columns_present(out, db, "invoice", "kind", "category_code", "non_po_rule_id", "authoriser"):
        return out
    if not b.block10_data(out, world):
        return out
    client = TestClient(app)
    copy, letter = b.upload(client, world, "sahyadri.pdf"), b.upload(client, world, "engagement.pdf")

    def bill(category: str, taxable: str, *, supplier_code: str = "SUP-010", documents=None, **extra) -> Any:
        number = extra.pop("number", f"NB/{taxable}")
        on = extra.pop("on", None) or lib.TODAY
        body: dict[str, Any] = {
            "kind": "non_po",
            "supplier_code": supplier_code,
            "number": number,
            "date": str(on),
            "category_code": category,
            "cost_centre_code": "CC-ADM",
            "documents": documents if documents is not None else [{"id": copy, "kind": "copy"}],
            "lines": [{"description": f"{category} service", "qty": "1", "unit_price": taxable, "gst_rate": "18"}],
            **extra,
        }
        irn = b.irn_for(supplier_code, number, on)
        if irn:
            body["irn"] = irn
        return client.post("/api/invoices", json=body, headers=b.person(world, "AP"))

    # ---- N1: the auto band ----
    n1_resp = bill("UTL", "15000.00", number="SNL/2627/0458", on=date(2026, 11, 23))
    if n1_resp.status_code not in (200, 201):
        out.find("high", f"Sahyadri's bill was refused: {n1_resp.status_code} {n1_resp.text[:200]}")
        return out
    body = n1_resp.json()
    no = (body.get("invoice") or {}).get("no") if isinstance(body.get("invoice"), dict) else body.get("invoice")
    if body.get("status") != "awaiting_authorisation":
        out.find("high", f"a clean bill is {body.get('status')}, not waiting for its authoriser")
    if body.get("authoriser") != "U07":
        out.find("high", f"the authoriser is {body.get('authoriser')}; CC-ADM's owner U07 is due")
    detail = client.get(f"/api/invoices/{no}", headers=b.person(world, "AP"))
    if detail.status_code != 200:
        out.find("high", f"the bill's page answered {detail.status_code}")
    elif D(detail.json().get("total", 0)) != totals["N1"]:
        out.find("high", f"the bill totals {detail.json().get('total')}; {totals['N1']} is due")
    authorised = client.post(f"/api/invoices/{no}/authorise", json={}, headers=b.org_login(world, "U07"))
    if authorised.status_code != 200:
        out.find("high", f"U07 could not authorise the bill: {authorised.status_code} {authorised.text[:200]}")
    else:
        db.expire_all()
        row = b.all_rows(world, "select status, approval_rule_code, due_date, total from invoice where no = :n", n=no)[0]
        if row[0] != "approved" or str(row[1]) != "NPO-01":
            out.find("high", f"after authorising, the bill is {row[0]} under {row[1]}; NPO-01 approves it at once")
        if row[2] is not None and str(row[2]) != "2026-12-23":
            out.find("high", f"the due date is {row[2]}; NET30 from 23 Nov 2026 is 23 Dec 2026")
        if D(row[3]) != totals["N1"]:
            out.find("high", f"the recorded total is {row[3]}")

    # ---- N2: the manager's band, with its engagement letter ----
    # NPO-02 names the Manager (U07), who owns CC-ADM and would authorise the bill himself and then be left out of its chain:
    # the fee is booked to CC-PRD (owner U01, Operations), so U01 authorises and the Manager approves
    n2_resp = bill("PRF", "75000.00", supplier_code="SUP-011", number="MG/2627/112", on=date(2026, 11, 19),
                   documents=[{"id": copy, "kind": "copy"}, {"id": letter, "kind": "supporting"}],
                   cost_centre_code="CC-PRD")
    if n2_resp.status_code not in (200, 201):
        out.find("high", f"the accountant's bill with its letter was refused: {n2_resp.status_code} {n2_resp.text[:200]}")
    else:
        no2 = (n2_resp.json().get("invoice") or {}).get("no") if isinstance(n2_resp.json().get("invoice"), dict) else n2_resp.json().get("invoice")
        client.post(f"/api/invoices/{no2}/authorise", json={}, headers=b.org_login(world, "U01"))
        db.expire_all()
        status = b.one(world, "select status from invoice where no = :n", n=no2)
        steps = b.all_rows(world, "select approver from invoice_approval_step where invoice_no = :n order by step", n=no2)
        if status != "awaiting_approval" or [s[0] for s in steps] != ["U07"]:
            out.find("high", f"the PRF bill is {status} with steps {steps}; NPO-02 names the Manager U07 alone")

    # ---- N3 and the limits: each refusal, and nothing written ----
    before = int(b.one(world, "select count(*) from invoice"))
    refusals = [
        ("a PRF bill without its engagement letter", bill("PRF", "75000.00", supplier_code="SUP-011", number="MG/NOLETTER"), 422),
        ("a RAW bill", bill("RAW", "1000.00"), 409),
        ("a supplier not approved for UTL", bill("UTL", "1000.00", supplier_code="SUP-001"), 409),
        ("a capex GL", bill("UTL", "1000.00", gl_code="1430"), 409),
        ("a line that names an order line",
         client.post("/api/invoices", json={
             "kind": "non_po", "supplier_code": "SUP-010", "number": "X/1", "date": str(lib.TODAY),
             "category_code": "UTL", "cost_centre_code": "CC-ADM", "documents": [{"id": copy, "kind": "copy"}],
             "irn": b.irn_for("SUP-010", "X/1", lib.TODAY),
             "lines": [{"po_no": "PO-CKN-2526-00001", "po_line_no": 1, "qty": "1", "unit_price": "100", "gst_rate": "18"}],
         }, headers=b.person(world, "AP")), 422),
    ]
    blocked_sup = [s["code"] for s in b.master("supplier") if s["status"] != "active"]
    if blocked_sup:
        refusals.append((f"a bill of the {blocked_sup[0]} supplier", bill("UTL", "1000.00", supplier_code=blocked_sup[0],
                                                                        documents=[{"id": copy, "kind": "copy"}], number="B/1"), 409))
    for label, resp, want in refusals:
        if resp.status_code != want:
            out.find("high", f"{label} answered {resp.status_code} (want {want}): {resp.text[:160]}")
    out.metrics["refusals checked"] = len(refusals)
    if int(b.one(world, "select count(*) from invoice")) != before:
        out.find("high", "a refused bill was written anyway")

    allowed = bill("UTL", "42372.88", number="SNL/2627/0459")
    if allowed.status_code not in (200, 201):
        out.find("high", f"42,372.88 (a total of exactly 50,000.00) was refused: {allowed.status_code} {allowed.text[:160]}")
    over = bill("UTL", "42373.73", number="SNL/2627/0460")
    if over.status_code != 409:
        out.find("high", f"a total of 50,001.00 was taken: {over.status_code} {over.text[:160]}")
    elif "50,000" not in over.text and "50000" not in over.text:
        out.find("medium", f"the refusal does not name the limit: {over.text[:160]}")
    return out
