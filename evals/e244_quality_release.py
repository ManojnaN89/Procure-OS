"""E244: the batch is released by the person who inspected it, never by the one who received the goods, and only with the
certificate its category requires verified by a second person.

Independence: written from the WP15 scope (§10 WP15.4, 15.5) and block 9's inspection rules (task 3.8, DF-35), never from
the implementation. The oracle is this eval's own reading of the receipt it typed and of the two people it uses: the units
of a batch are not received for the order until an inspection decides them, the receiver may not decide them, a category
that requires a certificate is not released without one verified, the person who uploaded it may not verify it, and the
release names the inspector.

Scenario (one order of an item whose category requires a certificate, received in one batch):
- The receipt waits: the batch is in quarantine and the order line has received nothing.
- The receiver's own inspection is refused; so is an inspection with no certificate on file.
- The certificate is uploaded, linked to the batch, and the uploader may not verify it; another person verifies it.
- The inspection then releases the batch: the units are received, the batch says who released it and when, and the
  release is audited.
Mutations caught: the receiver inspecting (and releasing) their own receipt; a release without a verified certificate; the
uploader verifying their own certificate; the batch staying in quarantine after a good inspection.
"""

from typing import Any

import batchlib
import block1 as b
import env
import lib
from lib import Outcome

ID = "E244"
TITLE = "The inspection releases a batch, never by the receiver, and only with its certificate verified"
REQUIREMENT = (
    "WP15.4 and 15.5: quality release on block 9's inspection by a person other than the receiver; a certificate per "
    "category where required, uploaded through the documents service and verified by a second person before release"
)
PREFIX = "e244"


def run(ctx: Any) -> Outcome:
    env.forget_tenants(PREFIX)
    try:
        return _run(ctx)
    finally:
        env.forget_tenants(PREFIX)


def _run(ctx: Any) -> Outcome:
    from fastapi.testclient import TestClient

    from p2p.main import app

    out = Outcome(True)
    check = b.Checker(out)
    lib.capture_mail()
    client = TestClient(app)
    shop = batchlib.Shop(PREFIX, client)
    item, loc = shop.item, shop.location
    category = str(shop.one("select category_code from item where code = :i", i=item))
    shop.mark_batch(item, certificate=category, inspection=True)
    shop.empty_stock(item)
    po, line = shop.plant_order(item, "10", "100", "2026-12-05", no="PO-E244")

    r = shop.receive(po, line, "10", batch="B-9", expiry="2027-03-31")
    check(r.status_code == 200, f"the receipt answered {r.status_code}: {r.text[:200]}")
    body = b.js(r)
    receipt = body.get("receipt")
    check(body.get("pending_inspection") == [line], f"the receipt says {body}, expected line {line} waiting")
    lot = shop.lots(item).get("B-9") or {}
    check(str(lot.get("status")) == "quarantine", f"the batch is {lot.get('status')}, expected quarantine")
    check(b.D(shop.one("select received_qty from po_line where po_no = :p", p=po)) == 0,
          "goods waiting for their certificate were received for the order")

    # ---- the receiver may not inspect, and no inspection passes without the certificate
    decide = {"lines": [{"line_no": line, "qty_accepted": "10", "qty_rejected": "0"}]}
    r = shop.call("Store", "POST", f"/api/receipts/{receipt}/inspect", decide)
    check(r.status_code in (403, 409), f"the receiver's inspection answered {r.status_code}, expected a refusal: "
          f"{r.text[:160]}")  # fmt: skip
    r = shop.call("Quality", "POST", f"/api/receipts/{receipt}/inspect", decide)
    check(r.status_code == 409 and "certificate" in r.text, f"the inspection with no certificate answered "
          f"{r.status_code}: {r.text[:200]}")  # fmt: skip
    check(str((shop.lots(item).get("B-9") or {}).get("status")) == "quarantine",
          "a refused inspection released the batch")

    # ---- the certificate: uploaded, linked, verified by another person
    up = client.post(
        "/api/files",
        files={"file": ("coa.pdf", b"%PDF-1.4 certificate of analysis", "application/pdf")},
        params={"doc_type": "lot_certificate"},
        headers=shop.headers("Quality"),
    )
    check(up.status_code == 201, f"the upload answered {up.status_code}: {up.text[:200]}")
    document = b.js(up).get("id")
    lot_id = int(shop.one("select lot_id from stock_lot where gr_no = :g", g=receipt))
    r = shop.call("Quality", "POST", f"/api/inventory/batches/{lot_id}/certificate",
                  {"document_id": document, "number": "COA-9"})  # fmt: skip
    check(r.status_code == 200, f"linking the certificate answered {r.status_code}: {r.text[:200]}")
    r = shop.call("Quality", "POST", f"/api/inventory/batches/{lot_id}/certificate/verify", {})
    check(r.status_code == 409, f"the uploader verifying it answered {r.status_code}, expected a refusal: "
          f"{r.text[:160]}")  # fmt: skip
    r = shop.call("Store", "POST", f"/api/inventory/batches/{lot_id}/certificate/verify", {})
    check(r.status_code == 200, f"the second person's verification answered {r.status_code}: {r.text[:200]}")
    lot = shop.lots(item).get("B-9") or {}
    check(str(lot.get("certificate_no")) == "COA-9" and lot.get("certificate_verified_at"),
          f"the batch shows certificate {lot.get('certificate_no')} verified {lot.get('certificate_verified_at')}")

    # ---- now the inspection releases it
    r = shop.call("Quality", "POST", f"/api/receipts/{receipt}/inspect", decide)
    check(r.status_code == 200, f"the inspection answered {r.status_code}: {r.text[:200]}")
    lot = shop.lots(item).get("B-9") or {}
    check(str(lot.get("status")) == "released", f"the batch is {lot.get('status')}, expected released")
    check(bool(lot.get("released_by")) and lot.get("released_by") != shop.one(
        "select received_by from goods_receipt where no = :g", g=receipt),  # fmt: skip
        f"the batch was released by {lot.get('released_by')}, the person who received it")
    check(b.D(shop.one("select received_qty from po_line where po_no = :p", p=po)) == b.D(10),
          "the released units were not received for the order")
    check(b.D(shop.one("select on_hand from stock_batch_level where lot_id = :l", l=lot_id)) == b.D(10),
          "the released batch does not hold its ten units")  # fmt: skip
    actions = {str(r[0]) for r in shop.q("select distinct action from audit_event")}
    check({"stock.lot_certificate", "stock.lot_certificate_verify", "stock.lot_release"} <= actions,
          f"the audit has {sorted(a for a in actions if a.startswith('stock.'))}, expected the certificate and the "
          f"release")  # fmt: skip

    out.metrics.update({"checks": check.done, "failed": len(check.failed)})
    out.notes += [
        "The certificate is an ordinary stored file (`/api/files`) linked to the batch: the eval never asks for a second "
        "document store.",
        "Spec gap: who may verify a certificate is not named beyond 'a second person'; this eval has the Store role do "
        "it, which holds grn.inspect in the dataset.",
    ]
    return out
