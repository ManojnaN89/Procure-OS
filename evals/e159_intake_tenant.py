"""E159: the invoice intake stays inside its company (block 10 T1, P1).

Brightwave's AP opens an Apex bill: 404. It enters Apex's supplier number: no rule of its own applies and nothing is
written. Apex's Store cannot list drafts but Apex's AP can, and a bill's own authoriser may open that one bill and no
other. The two companies' keys live in separate databases, so the same number in both is no duplicate.

Mutations this eval must catch: the permission check missing on drafts; another company's rule used for a bill.
"""

import blocks913 as b
import lib
from lib import Outcome

ID = "E159"
TITLE = "Invoice intake, drafts and bills never cross the company boundary"
REQUIREMENT = (
    "Block 10 (10.11, T1, P1): drafts need invoice.view or invoice.book; a bill is readable by its authoriser and step "
    "approvers only; another company's invoice, supplier and rule are never seen; keys are per company"
)


def run(ctx) -> Outcome:
    out = Outcome(True)
    if not b.interface(
        out,
        "POST /api/invoices",
        "GET /api/invoices/{no}",
        "GET /api/invoice-drafts",
        "POST /api/invoice-drafts/upload",
    ):
        return out
    out.notes.append("mutation it must catch: drafts listable by any login of the company")
    out.notes.append("mutation it must catch: another company's non_po_rule used for this company's bill")
    from fastapi.testclient import TestClient
    from p2p.main import app

    b.at(lib.TODAY)
    world = lib.build_world("e159")
    db = world.db
    if not b.block10_data(out, world):
        return out
    # The demo can give both centres to the same person. Plant distinct owners for the access check.
    db.execute(b.sa_text("update cost_centre set owner_user = 'U07' where code = 'CC-ADM'"))
    db.commit()
    client = TestClient(app)
    copy = b.upload(client, world, "bill.pdf")
    made = client.post(
        "/api/invoices",
        json={
            "kind": "non_po", "supplier_code": "SUP-010", "number": "SNL/2627/0458",
            "date": str(lib.TODAY), "category_code": "UTL", "cost_centre_code": "CC-ADM",
            "irn": b.irn_for("SUP-010", "SNL/2627/0458", lib.TODAY),
            "documents": [{"id": copy, "kind": "copy"}],
            "lines": [{"description": "internet", "qty": "1", "unit_price": "15000.00", "gst_rate": "18"}],
        },
        headers=b.person(world, "AP"),
    )
    if made.status_code not in (200, 201):
        out.find("high", f"Apex's bill was refused: {made.status_code} {made.text[:200]}")
        return out
    if made.json().get("authoriser") != "U07":
        out.find("high", f"the CC-ADM bill waits for {made.json().get('authoriser')}, not its owner U07")
    no = made.json().get("invoice")
    no = no.get("no") if isinstance(no, dict) else no

    other = b.second_company(ctx, b.BRIGHTWAVE)  # the IT services company has none of Apex's suppliers or rules
    foreign = b.person(other, "AP")
    if client.get(f"/api/invoices/{no}", headers=foreign).status_code != 404:
        out.find("high", "another company opened an Apex bill")
    if client.get("/api/invoice-drafts", headers=foreign).status_code == 200:
        listing = client.get("/api/invoice-drafts", headers=foreign).json()
        if listing:
            out.find("high", "another company's draft list is not empty")
    crossed = client.post(
        "/api/invoices",
        json={
            "kind": "non_po", "supplier_code": "SUP-010", "number": "SNL/2627/0458",
            "date": str(lib.TODAY), "category_code": "UTL", "cost_centre_code": "CC-ADM",
            "irn": b.irn_for("SUP-010", "SNL/2627/0458", lib.TODAY),
            "documents": [{"id": b.upload(client, other, "x.pdf"), "kind": "copy"}],
            "lines": [{"description": "internet", "qty": "1", "unit_price": "15000.00", "gst_rate": "18"}],
        },
        headers=foreign,
    )
    if crossed.status_code in (200, 201):
        out.find("high", "another company entered a bill on Apex's supplier and category rule")

    # the bill's own authoriser may open that bill and not another. U01 owns CC-MNT and holds no invoice permission,
    # so the only way he reads a bill is as that bill's authoriser (block 10 §10.11, the spec's P1).
    second = client.post(
        "/api/invoices",
        json={
            "kind": "non_po", "supplier_code": "SUP-010", "number": "SNL/2627/0459",
            "date": str(lib.TODAY), "category_code": "UTL", "cost_centre_code": "CC-MNT",
            "irn": b.irn_for("SUP-010", "SNL/2627/0459", lib.TODAY),
            "documents": [{"id": copy, "kind": "copy"}],
            "lines": [{"description": "internet", "qty": "1", "unit_price": "1000.00", "gst_rate": "18"}],
        },
        headers=b.person(world, "AP"),
    )
    if second.status_code not in (200, 201):
        out.find("high", f"the bill on CC-MNT was refused: {second.status_code} {second.text[:200]}")
    else:
        no2 = second.json().get("invoice")
        no2 = no2.get("no") if isinstance(no2, dict) else no2
        if second.json().get("authoriser") != "U01":
            out.find("high", f"the CC-MNT bill waits for {second.json().get('authoriser')}, not its owner U01")
        own = client.get(f"/api/invoices/{no2}", headers=b.org_login(world, "U01", "Requester"))
        if own.status_code != 200:
            out.find("high", f"the bill's own authoriser cannot open it: {own.status_code}")
        another = client.get(f"/api/invoices/{no}", headers=b.org_login(world, "U01", "Requester"))
        if another.status_code != 403:
            out.find("high", f"the authoriser of one bill opened another: {another.status_code}")
    if client.get("/api/invoice-drafts", headers=b.person(world, "Store")).status_code != 403:
        out.find("high", "the store can list invoice drafts")
    if client.get("/api/invoice-drafts", headers=b.person(world, "AP")).status_code != 200:
        out.find("high", "AP cannot list invoice drafts")
    return out
