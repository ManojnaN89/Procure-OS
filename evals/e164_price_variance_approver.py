"""E164: accepting a price variance is a proposal for the person the rule names, and for nobody else (block 11 11.5).

Ten units of RM-02 at 530.00 against an order at 480.00: 50.00 over per unit, 500.00 on the line - exactly the rupee limit
but 10.42% over, so the line blocks and the variance is 500.00. The proposal must name the purchase manager (the
`price_variance` row, VAR-01) and it must be refused to finance, to the person who entered it and to the person who asked
for the release, and to the receiver of the goods (rule 7).

Mutations this eval must catch: any `invoice.approve` holder accepting a price variance; the receiver of the goods
approving the release.
"""

import blocks913 as b
import lib
from lib import D, Outcome
from typing import Any

ID = "E164"
TITLE = "Only the price variance rule's person accepts a price, never finance, the enterer or the receiver"
REQUIREMENT = (
    "Block 11 (11.5, rule 5, rule 7, C1, OP-2): a price block is a proposal for the person the `price_variance` rule names, "
    "who is not a maker of the order, the enterer, the asker or the receiver; the variance and the rule version are kept"
)


def rule_approver(world: Any, value: D) -> str | None:
    """The first role the dataset's price_variance rows name for that value, turned into the person holding it."""
    rows_ = [r for r in b.master("approval_rule") if r["document"] == "price_variance"]
    rows_ = [r for r in rows_ if D(r["min_value"]) <= value <= D(r["max_value"])]
    if not rows_:
        return None
    role = (rows_[0]["approver_chain"] or "").split(">")[0].strip()
    for r in b.master("approver_role"):
        if r["role"] == role:
            if r["source"] == "designation":
                return next((u["code"] for u in b.master("user") if u["designation"] == r["value"]), None)
            return r["value"]
    return None


def run(ctx) -> Outcome:
    out = Outcome(True)
    variance = b.paise((D("530.00") - D("480.00")) * 10)
    out.metrics["variance on the line"] = str(variance)
    if variance != D("500.00"):
        out.find("high", "this eval's own variance is wrong")
    if not b.interface(
        out,
        "POST /api/purchase-orders/{no}/receive",
        "POST /api/invoices",
        "POST /api/invoices/{no}/release",
        "POST /api/admin/proposals/{proposal_id}/approve",
    ):
        return out
    out.notes.append("mutation it must catch: finance accepting a price variance")
    out.notes.append("mutation it must catch: the person who received the goods approving the release")
    from fastapi.testclient import TestClient

    from p2p.main import app

    b.at(lib.TODAY)
    world = lib.build_world("e164")
    db = world.db
    if not b.columns_present(out, db, "invoice", "variance_accepted"):
        return out
    client = TestClient(app)
    approver = rule_approver(world, variance)
    out.metrics["the rule's person"] = approver
    if approver is None:
        out.find("high", "the dataset's price_variance rule names nobody for 500.00")
        return out
    po = b.plant_order(world, supplier_code="SUP-001", lines=[
        {"item": "RM-02", "qty": 100, "price": "480.00", "rate": 18},
    ])
    received = b.receive(client, world, po, [{"line": 1, "qty": 10}])
    if received.status_code != 200:
        out.find("high", f"the receipt was refused: {received.status_code}")
        return out
    entered = b.enter_invoice(
        client, world, supplier_code="SUP-001", number="DCC/2612/0301", on=str(lib.TODAY),
        lines=[{"po_no": po, "po_line_no": 1, "qty": 10, "unit_price": "530.00", "gst_rate": 18}],
    )
    if entered.status_code not in (200, 201):
        out.find("high", f"the priced invoice was refused outright: {entered.status_code} {entered.text[:200]}")
        return out
    no = entered.json().get("invoice")
    no = no.get("no") if isinstance(no, dict) else no
    asked = client.post(f"/api/invoices/{no}/release", json={"reason": "the supplier's new list price"},
                        headers=b.person(world, "AP"))
    if asked.status_code not in (200, 201, 202):
        out.find("high", f"AP could not ask to accept the price: {asked.status_code} {asked.text[:200]}")
        return out
    body = asked.json()
    pid = body.get("proposal_id")
    out.metrics["the proposal"] = {k: body.get(k) for k in ("kind", "variance", "approver")}
    if D(body.get("variance", 0)) != variance:
        out.find("high", f"the proposal carries a variance of {body.get('variance')}; {variance} is due")
    if body.get("kind") not in (None, "price"):
        out.find("high", f"a price block asked for `{body.get('kind')}` release")
    if str(body.get("approver") or "") not in (approver, "U08"):
        out.find("high", f"the proposal names {body.get('approver')}; the rule names {approver} (U08)")

    for label, headers in (
        ("finance", b.org_login(world, "U05")),
        ("the enterer", b.person(world, "AP")),
        ("the receiver", b.org_login(world, "U02", "Store")),
    ):
        refused = client.post(f"/api/admin/proposals/{pid}/approve", json={}, headers=headers)
        if refused.status_code != 403:
            out.find("high", f"{label} accepted a price variance: {refused.status_code}")
    ok = client.post(f"/api/admin/proposals/{pid}/approve", json={}, headers=b.org_login(world, "U08"))
    if ok.status_code != 200:
        out.find("high", f"the rule's person could not accept the price: {ok.status_code} {ok.text[:200]}")
        return out
    db.expire_all()
    status, accepted = b.all_rows(world, "select status, variance_accepted from invoice where no = :n", n=no)[0]
    kinds = [r[0] for r in b.all_rows(world, "select resolution_kind from match_result where invoice_no = :n", n=no)]
    out.metrics["after the acceptance"] = f"{status} variance {accepted} {kinds}"
    if status != "approved" or D(accepted) != variance:
        out.find("high", f"after the acceptance the invoice is {status} with variance {accepted}")
    if "price_accepted" not in kinds:
        out.find("high", "the match rows do not record that the price was accepted")
    if b.audit_rows(world, "invoice.variance_accepted") < 1:
        out.find("high", "accepting a price variance wrote no audit row")
    return out
