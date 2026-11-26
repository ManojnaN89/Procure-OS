"""E174: an advance has its own approval, is paid in a run, is used by the invoice and must be recovered to cancel (block 12 Y9, Y9b).

An order of 32,500.00 plus 18% (38,350.00) on ADV30N30 terms: buyer asks 30% - 11,505.00 gross on 9,750.00 taxable - and the
purchase manager approves it (ADV-01), never the buyer. No tax row exists before the advance is settled. The invoice for the
whole order then takes 11,505.00 off, so 26,845.00 is payable and the tax base is 22,750.00. Cancelling the order with the
advance paid is refused until a debit note recovers it.

Mutations this eval must catch: an advance paid with no approval (DF-17); cancelling an order with a paid advance.
"""

import blocks913 as b
import lib
from lib import D, Outcome

ID = "E174"
TITLE = "An advance is approved, paid, used by the invoice, and recovered before the order may be cancelled"
REQUIREMENT = (
    "Block 12 (2.3, 12.6, D-18, D-23, DF-17, AT-06, OP-12 to OP-14): a request within the terms' percentage, approved by "
    "the `advance` rule's person and never its asker; paid in a run; its tax written only when paid; the invoice takes it "
    "off; a paid advance refuses the cancel until a debit note recovers it"
)


def run(ctx) -> Outcome:
    out = Outcome(True)
    taxable = b.paise(D("32500.00"))
    advance = b.paise(D("38350.00") * 30 / 100)
    advance_taxable = b.paise(taxable * 30 / 100)
    out.metrics["advance gross / taxable"] = f"{advance} / {advance_taxable}"
    if (advance, advance_taxable) != (D("11505.00"), D("9750.00")):
        out.find("high", "this eval's own advance arithmetic is wrong")
        return out
    if not b.interface(
        out,
        "POST /api/purchase-orders/{no}/advance",
        "GET /api/advances",
        "POST /api/advances/{id}/recover",
        "POST /api/payment-runs",
    ):
        return out
    out.notes.append("mutation it must catch: an advance paid without its own approval")
    out.notes.append(
        "mutation it must catch: an order cancelled while its advance is unpaid back"
    )
    from fastapi.testclient import TestClient
    from p2p.main import app

    b.at(lib.TODAY)
    world = lib.build_world("e174")
    db = world.db
    if not b.columns_present(out, db, "advance_request", "status", "recovery_note"):
        return out
    client = TestClient(app)
    terms = [
        r for r in b.master("payment_terms") if D(r["advance_pct"]) == D("30")
    ] or [r for r in b.master("payment_terms") if D(r["advance_pct"]) > 0]
    if not terms:
        out.find(
            "medium",
            "the dataset has no payment terms with an advance; ADV30N30 is block 12's data step",
        )
        return out
    po = b.plant_order(
        world,
        supplier_code="SUP-001",
        terms=terms[0]["code"],
        lines=[
            {"item": "RM-01", "qty": 50, "price": "650.00", "rate": 18},
        ],
    )
    pct = D(terms[0]["advance_pct"])
    over = client.post(
        f"/api/purchase-orders/{po}/advance",
        json={"pct": str(pct + 1), "reason": "more up front"},
        headers=b.person(world, "Buyer"),
    )
    if over.status_code != 422:
        out.find(
            "high", f"an advance above the terms answered {over.status_code}, not 422"
        )

    def paid_advance(po_no: str, label: str, *, window_days: int = 365) -> str | None:
        """Ask, approve and settle an advance on an order; assert its 194Q base is the advance's taxable share."""
        request = client.post(
            f"/api/purchase-orders/{po_no}/advance",
            json={"pct": str(pct), "reason": "advance for this order"},
            headers=b.person(world, "Buyer"),
        )
        if request.status_code not in (200, 201):
            out.find(
                "high",
                f"{label}: the buyer could not ask for the advance: {request.status_code} {request.text[:200]}",
            )
            return None
        body = request.json()
        out.metrics[f"{label}: request"] = {
            k: body.get(k) for k in ("gross", "taxable", "approver")
        }
        if (
            D(body.get("gross", 0)) != advance
            or D(body.get("taxable", 0)) != advance_taxable
        ):
            out.find(
                "high",
                f"{label}: the advance is {body.get('gross')} gross / {body.get('taxable')} taxable",
            )
        proposal = b.one(
            world,
            "select p.id from proposal p join advance_request a on a.id = (p.payload->>'request_id')::int "
            "where p.action = 'advance.approve' and p.status = 'pending' and a.po_no = :p order by p.id desc limit 1",
            p=po_no,
        )
        if proposal is None:
            out.find(
                "high", f"{label}: asking for an advance made no approval proposal"
            )
            return None
        refused = client.post(
            f"/api/admin/proposals/{proposal}/approve",
            json={},
            headers=b.person(world, "Buyer"),
        )
        if refused.status_code != 403:
            out.find(
                "high",
                f"{label}: the buyer approved his own advance: {refused.status_code}",
            )
        if not b.all_rows(world, "select 1 from tds_entry"):
            out.notes.append(
                f"{label}: no tax row before the advance is paid, as DF-17 asks"
            )
        approved = client.post(
            f"/api/admin/proposals/{proposal}/approve",
            json={},
            headers=b.org_login(world, "U08"),
        )
        if approved.status_code != 200:
            out.find(
                "high",
                f"{label}: the purchase manager could not approve the advance: {approved.status_code}",
            )
            return None
        db.expire_all()
        if (
            b.one(world, "select status from advance_request where po_no = :p", p=po_no)
            != "approved"
        ):
            out.find("high", f"{label}: the approved advance request is not approved")

        box = lib.capture_mail()
        run_made = client.post(
            "/api/payment-runs",
            json={
                "run_date": str(lib.TODAY),
                "window_days": window_days,
                "include_advances": True,
            },
            headers=b.person(world, "Finance"),
        )
        if run_made.status_code != 200:
            out.find(
                "high",
                f"{label}: the advance did not enter a run: {run_made.status_code} {run_made.text[:200]}",
            )
            return None
        run_no = run_made.json().get("run")
        first = b.all_rows(
            world,
            "select type, amount from payment where run_no = :r order by no",
            r=run_no,
        )
        if first and first[0][0] != "advance":
            out.find(
                "high",
                f"{label}: the run's first payment is {first[0][0]}; an advance is paid first",
            )
        client.post(
            f"/api/payment-runs/{run_no}/code",
            json={},
            headers=b.org_login(world, "U09"),
        )
        code = next(
            (
                str(m["body"]).split("code is ")[1][:6]
                for m in reversed(box.sent)
                if "code is" in str(m.get("body"))
            ),
            None,
        )
        client.post(
            f"/api/payment-runs/{run_no}/approve",
            json={"code": code},
            headers=b.org_login(world, "U09"),
        )
        client.post(
            f"/api/payment-runs/{run_no}/file",
            json={},
            headers=b.person(world, "Finance"),
        )
        pay_no = b.one(
            world,
            "select no from payment where run_no = :r and type = 'advance' limit 1",
            r=run_no,
        )
        utr = "ADV" + "".join(ch for ch in po_no if ch.isdigit())
        statement = (
            "account,value_date,amount,utr,reference,narration,matched_payment_no\n"
            f"CBA-01,{lib.TODAY},-{advance},{utr},{pay_no},NEFT OUTWARD,\n"
        )
        client.post(
            "/api/payment-runs/statement",
            files={"file": ("s.csv", statement.encode(), "text/csv")},
            headers=b.person(world, "Finance"),
        )
        db.expire_all()
        rows = b.all_rows(
            world,
            "select section_code, base, amount from tds_entry where payment_no = :p",
            p=pay_no,
        )
        out.metrics[f"{label}: tax rows after the advance was paid"] = [
            str(r) for r in rows
        ]
        if not rows:
            out.find(
                "high",
                f"{label}: paying the advance booked no tax row (the base is its taxable part)",
            )
        else:
            if rows[0][0] != "194Q":
                out.find(
                    "high",
                    f"{label}: the advance's tax section is {rows[0][0]}, not 194Q",
                )
            if D(rows[0][1]) != advance_taxable:
                out.find(
                    "high",
                    f"{label}: the advance's tax base is {rows[0][1]}; {advance_taxable} is due",
                )
        return str(pay_no) if pay_no else None

    if not paid_advance(po, "Y9"):
        return out

    # The invoice can take the advance only after the store has accepted the goods.
    received = b.receive(client, world, po, [{"line": 1, "qty": 50}])
    if received.status_code != 200:
        out.find(
            "high",
            f"the goods for the advance invoice were refused: {received.status_code} {received.text[:160]}",
        )
        return out
    if received.json().get("pending_inspection"):
        inspected = b.inspect(
            client, world, received.json()["receipt"], [{"line": 1, "qty": 50}]
        )
        if inspected.status_code != 200:
            out.find(
                "high",
                f"the advance invoice's goods could not be accepted: {inspected.status_code}",
            )
            return out
    inv = b.enter_invoice(
        client,
        world,
        supplier_code="SUP-001",
        number="DCC/2612/0901",
        on=str(lib.TODAY),
        lines=[
            {
                "po_no": po,
                "po_line_no": 1,
                "qty": 50,
                "unit_price": "650.00",
                "gst_rate": 18,
            }
        ],
    )
    if inv.status_code not in (200, 201):
        out.find(
            "high",
            f"the invoice on the received goods was refused: {inv.status_code} {inv.text[:200]}",
        )
        return out
    no = inv.json().get("invoice")
    no = no.get("no") if isinstance(no, dict) else no
    db.expire_all()
    used, used_tax, total, inv_status = b.all_rows(
        world,
        "select advance_used, advance_taxable_used, total, status from invoice where no = :n",
        n=no,
    )[0]
    out.metrics["advance used / invoice total"] = (
        f"{used} / {total}; taxable {used_tax}; status {inv_status}"
    )
    if D(used) != advance or D(used_tax) != advance_taxable:
        out.find("high", f"the invoice took {used} gross / {used_tax} taxable of the advance off; "
                         f"{advance} / {advance_taxable} was paid")  # fmt: skip
    if D(total) - D(used) != D("26845.00"):
        out.find(
            "high",
            f"the invoice leaves {D(total) - D(used)} payable after the advance; 26845.00 is due",
        )

    # Y9b: a second order keeps the advance unused, so cancelling waits for its recovery note.
    po2 = b.plant_order(
        world,
        supplier_code="SUP-001",
        terms=terms[0]["code"],
        lines=[
            {"item": "RM-01", "qty": 50, "price": "650.00", "rate": 18},
        ],
    )
    if not paid_advance(po2, "Y9b", window_days=0):
        return out
    cancel = client.post(
        f"/api/purchase-orders/{po2}/cancel",
        json={"reason": "the supplier cannot supply"},
        headers=b.person(world, "Buyer"),
    )
    if cancel.status_code != 409:
        out.find(
            "high",
            f"an order with a paid advance was cancelled: {cancel.status_code} {cancel.text[:160]}",
        )
    elif "recover it before cancelling" not in cancel.text:
        out.find(
            "medium",
            f"the cancel refusal does not name the recovery: {cancel.text[:160]}",
        )
    advance_id = b.one(world, "select id from advance_request where po_no = :p", p=po2)
    rec = client.post(
        f"/api/advances/{advance_id}/recover",
        json={"reason": "the supplier cannot supply"},
        headers=b.person(world, "Finance"),
    )
    if rec.status_code not in (200, 201):
        out.find(
            "high",
            f"the advance could not be recovered: {rec.status_code} {rec.text[:200]}",
        )
    else:
        db.expire_all()
        note = b.one(
            world, "select recovery_note from advance_request where po_no = :p", p=po2
        )
        if not note:
            out.find("high", "recovering the advance made no debit note")
        if b.one(
            world, "select status from advance_request where po_no = :p", p=po2
        ) not in (
            "recovering",
            "recovered",
        ):
            out.find("high", "the request is not recovering after its note")
    return out
