"""E153: who authorises a bill and who approves it by amount, never the same person (block 10 N1, N2, N4, N5, N7).

A little bill (UTL, 17,700.00) approves itself once its cost centre's owner has authorised it; the accountant's fee
(88,500.00) goes to the Manager (the four-role Apex; the fee is booked to CC-PRD, whose owner U01 authorises it); AP may not authorise its own bill, the authoriser may not decide a step that is
not his, the Manager's rejection cancels the bill and frees the number, and Brightwave's internet bill follows its
own rule (auto, authoriser U08). Due dates and the approval-band arithmetic are this eval's own.

Mutations this eval must catch: the person who entered the bill authorising it; the approver taken by value from the
wrong band or from the user's limit instead of the rule table.
"""

from datetime import date
from typing import Any

import blocks913 as b
import lib
from lib import D, Outcome

ID = "E153"
TITLE = "Authorisation by the cost centre's owner, approval by amount, and nobody decides their own bill"
REQUIREMENT = (
    "Block 10 (10.2, 10.3, OP-3, OP-4): the authoriser is the cost centre's owner and never the enterer; the chain comes "
    "from the non_po_invoice rows by total; the enterer and authoriser never approve; a rejection cancels and frees the "
    "number; a bill's due date runs from its authorisation for a small supplier"
)


def run(ctx) -> Outcome:
    out = Outcome(True)
    fee = b.line_amounts(1, "75000.00", 18, True)
    fee_total = fee["taxable"] + fee["cgst"] + fee["sgst"]
    out.metrics["the fee's total"] = str(fee_total)
    if not b.interface(
        out,
        "POST /api/invoices",
        "POST /api/invoices/{no}/authorise",
        "POST /api/invoices/{no}/approve",
        "POST /api/invoices/{no}/reject",
    ):
        return out
    out.notes.append("mutation it must catch: AP authorising the bill it entered")
    out.notes.append("mutation it must catch: the finance manager's step decided by the plant head")
    from fastapi.testclient import TestClient

    from p2p.main import app

    b.at(date(2026, 11, 27))
    world = lib.build_world("e153")
    db = world.db
    if not b.columns_present(out, db, "invoice", "authoriser", "authorised_by", "approved_by"):
        return out
    if not b.block10_data(out, world):
        return out
    client = TestClient(app)
    copy, letter = b.upload(client, world, "bill.pdf"), b.upload(client, world, "letter.pdf")

    def enter(category: str, taxable: str, *, supplier_code: str, number: str, supporting: bool,
              on: str = "2026-11-23", reason: str | None = None, cost_centre: str = "CC-ADM") -> Any:
        docs = [{"id": copy, "kind": "copy"}] + ([{"id": letter, "kind": "supporting"}] if supporting else [])
        body: dict[str, Any] = {
            "kind": "non_po",
            "supplier_code": supplier_code,
            "number": number,
            "date": on,
            "category_code": category,
            "cost_centre_code": cost_centre,
            "documents": docs,
            "lines": [{"description": category, "qty": "1", "unit_price": taxable, "gst_rate": "18"}],
        }
        irn = b.irn_for(supplier_code, number, on)
        if irn:
            body["irn"] = irn
        if reason:
            body["not_duplicate_reason"] = reason
        return client.post("/api/invoices", json=body, headers=b.person(world, "AP"))

    small = enter("UTL", "15000.00", supplier_code="SUP-010", number="SNL/2627/0458", supporting=False)
    if small.status_code not in (200, 201):
        out.find("high", f"the UTL bill was refused: {small.status_code} {small.text[:200]}")
        return out
    no_small = small.json().get("invoice")
    no_small = no_small.get("no") if isinstance(no_small, dict) else no_small
    refused = client.post(f"/api/invoices/{no_small}/authorise", json={}, headers=b.person(world, "AP"))
    if refused.status_code != 403:
        out.find("high", f"AP authorised its own bill: {refused.status_code}")
    ok = client.post(f"/api/invoices/{no_small}/authorise", json={}, headers=b.org_login(world, "U07"))
    if ok.status_code != 200:
        out.find("high", f"the owner could not authorise: {ok.status_code} {ok.text[:200]}")
    db.expire_all()
    row = b.all_rows(
        world, "select status, authorised_by, approved_by, approval_rule_code, due_date from invoice where no = :n", n=no_small
    )[0]
    out.metrics["the small bill after authorisation"] = row
    u07 = str(world.org_logins.get("U07") or "")
    # `authorised_by`/`approved_by` are the acting login's id; the authoriser column keeps the org code
    if (row[0], str(row[1]), str(row[2]), str(row[3])) != ("approved", "U07", u07, "NPO-01"):
        out.find(
            "high",
            f"the small bill reads {row}: the auto band approves on the owner's authorisation (login {u07}), "
            "approved_by that same person, under NPO-01",
        )
    if row[4] is not None and str(row[4]) != "2026-12-23":
        out.find("high", f"its due date is {row[4]}; NET30 from the bill of 23 Nov 2026 is 23 Dec 2026")

    # The Manager (U07) approves a fee above 50,000 (NPO-02) and owns CC-ADM, so he would authorise it himself and be left
    # out of its chain: the fee is booked to CC-PRD, whose owner U01 (Operations) authorises
    fee_resp = enter("PRF", "75000.00", supplier_code="SUP-011", number="MG/2627/112", supporting=True,
                     cost_centre="CC-PRD")
    if fee_resp.status_code not in (200, 201):
        out.find("high", f"the fee was refused: {fee_resp.status_code} {fee_resp.text[:200]}")
        return out
    no_fee = fee_resp.json().get("invoice")
    no_fee = no_fee.get("no") if isinstance(no_fee, dict) else no_fee
    client.post(f"/api/invoices/{no_fee}/authorise", json={}, headers=b.org_login(world, "U01"))
    wrong = client.post(f"/api/invoices/{no_fee}/approve", json={}, headers=b.org_login(world, "U01"))
    if wrong.status_code != 403:
        out.find("high", f"the authoriser approved the bill as well: {wrong.status_code}")
    approved = client.post(f"/api/invoices/{no_fee}/approve", json={}, headers=b.org_login(world, "U07"))
    if approved.status_code != 200:
        out.find("high", f"the Manager could not approve the fee: {approved.status_code} {approved.text[:200]}")
    else:
        db.expire_all()
        got = b.all_rows(world, "select status, approved_by, due_date, total from invoice where no = :n", n=no_fee)[0]
        out.metrics["the fee after approval"] = str(got)
        u07 = str(world.org_logins.get("U07") or "")
        if (got[0], str(got[1]), str(got[2])) != ("approved", u07, "2026-12-27"):
            out.find(
                "high",
                f"the fee reads {got}: the Manager (login {u07}) approved it on 27 Nov, and a micro supplier's 30-day "
                "agreement makes 27 Dec the earlier of the two deadlines",
            )
        if D(got[3]) != fee_total:
            out.find("high", f"the fee's total is {got[3]}, not {fee_total}")
    if b.audit_rows(world, "invoice.approve_step") < 1 or b.audit_rows(world, "invoice.approve") < 1:
        out.find("high", "approving a bill wrote no audit row")

    # ---- N5: a rejection cancels and frees the number ----
    again = enter("PRF", "75000.00", supplier_code="SUP-011", number="MG/2627/113", supporting=True,
                  reason="a second engagement, a different matter", cost_centre="CC-PRD")
    if again.status_code not in (200, 201):
        out.find("high", f"the bill for the rejection was refused: {again.status_code} {again.text[:200]}")
        return out
    no_again = again.json().get("invoice")
    no_again = no_again.get("no") if isinstance(no_again, dict) else no_again
    client.post(f"/api/invoices/{no_again}/authorise", json={}, headers=b.org_login(world, "U01"))
    rejected = client.post(f"/api/invoices/{no_again}/reject", json={"reason": "fee not agreed"},
                           headers=b.org_login(world, "U07"))
    if rejected.status_code != 200:
        out.find("high", f"the Manager could not reject: {rejected.status_code} {rejected.text[:200]}")
    else:
        db.expire_all()
        status, reason = b.all_rows(world, "select status, cancel_reason from invoice where no = :n", n=no_again)[0]
        if status != "cancelled" or "fee not agreed" not in (reason or ""):
            out.find("high", f"the rejected bill is {status} with reason {reason!r}")
        if b.all_rows(world, "select 1 from task where kind = 'invoice_approve' and status = 'open'"):
            out.find("medium", "an open approval task survived the rejection")
        entered_again = enter("PRF", "75000.00", supplier_code="SUP-011", number="MG/2627/113", supporting=True,
                              reason="re-entered after the rejection", cost_centre="CC-PRD")
        if entered_again.status_code not in (200, 201) or entered_again.json().get("status") == "cancelled":
            out.find("high", f"the number of a cancelled bill could not be entered again: {entered_again.status_code} {entered_again.text[:160]}")

    # ---- N7: Brightwave's own rule ----
    bw = lib.ROOT / "data" / "datasets" / "brightwave-v1"
    other = lib.build_world("e153b", dataset=bw)
    if not b.block10_data(out, other, bw):
        return out
    bw_copy = b.upload(TestClient(app), other, "nandi.pdf")
    bw_client = TestClient(app)
    tel = bw_client.post(
        "/api/invoices",
        json={
            "kind": "non_po", "supplier_code": "SUP-007", "number": "NFN/2627/1187",
            "date": "2026-11-23", "category_code": "TEL", "cost_centre_code": "CC-ITO",
            "documents": [{"id": bw_copy, "kind": "copy"}],
            "lines": [{"description": "office internet", "qty": "1", "unit_price": "25000.00", "gst_rate": "18"}],
        },
        headers=b.person(other, "AP"),
    )
    if tel.status_code not in (200, 201):
        out.find("high", f"Brightwave's internet bill was refused: {tel.status_code} {tel.text[:200]}")
        return out
    if tel.json().get("authoriser") != "U08":
        out.find("high", f"Brightwave's bill waits for {tel.json().get('authoriser')}, not the ITO owner U08")
    no_tel = tel.json().get("invoice")
    no_tel = no_tel.get("no") if isinstance(no_tel, dict) else no_tel
    bw_client.post(f"/api/invoices/{no_tel}/authorise", json={}, headers=b.org_login(other, "U08"))
    other.db.expire_all()
    status, due = b.all_rows(other, "select status, due_date from invoice where no = :n", n=no_tel)[0]
    if status != "approved" or str(due) != "2026-12-23":
        out.find("high", f"Brightwave's bill is {status}, due {due}: its auto band and NET30 give 23 Dec 2026")
    return out
