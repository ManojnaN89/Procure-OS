"""Round 2, wave 2 rules (owner, 11 Dec): a new supplier reaches the activator only once its checks pass and the person
who checked its identity never activates it; approval limits on the value before GST; plain rule words; budget periods
by quarter; the Manager's "award to recommended instead"; and "Coming up" on the dashboards."""

from datetime import date
from decimal import Decimal

from sqlalchemy import text
from sqlalchemy.orm import Session
from test_autopilot_supplier_controls import People, client, people  # noqa: F401 - fixture
from test_orders import _headers, _logins, shop  # noqa: F401 - fixtures
from test_po_tiers import _gate, _order, _po, tiers  # noqa: F401 - fixtures
from test_prospects import _proof
from test_sourcing import Outbox, db, outbox  # noqa: F401 - fixtures

from p2p.formulas.calendar import business_today
from p2p.masters import supplier_status
from p2p.platform.sod import user


def _unchecked(p: People) -> int:
    """S6 back to a draft whose identity nobody has checked yet, registered by the buyer; returns a proof file."""
    p.db.execute(
        text("update supplier set identity_checked_at = null, identity_checked_by = null, registered_by = :b "
             "where code = 'S6'"),
        {"b": user(p.buyer).identity},
    )  # fmt: skip
    proof = _proof(p.db, "S6")
    p.db.commit()
    return proof


def _check(p: People, who: int, proof: int) -> int:
    body = {
        "method": "pan_and_gstin_online",
        "document_ids": [proof],
        "note": "PAN and GSTIN checked online",
    }
    return client.post("/api/vendors/S6/identity-check", json=body, headers=p.h(who, "Approver")).status_code


# ---- a new supplier and its checks --------------------------------------------------------------------------------


def test_given_the_activator_checked_the_identity_when_they_activate_then_it_is_refused(
    people: People,
) -> None:  # noqa: F811
    p = people
    proof = _unchecked(p)
    assert _check(p, p.pm, proof) == 200  # the purchase manager may check (the Approver role verifies)

    refused = client.post(
        "/api/suppliers/S6/activate",
        json={"reason": "Ready"},
        headers=p.h(p.pm, "Approver"),
    )

    assert refused.status_code == 403 and "segregation of duties" in refused.json()["detail"]
    p.db.expire_all()
    assert p.db.execute(text("select status from supplier where code = 'S6'")).scalar_one() == "draft"
    queue = supplier_status.onboarding_queue(p.db, p.pm, date_today())
    s6 = next(r for r in queue["to_activate"] if r["id"] == "S6")
    assert s6["ready_to_activate"] is False and supplier_status.CHECKER_ACTIVATES in s6["reasons"]
    many = supplier_status.activate_many(p.db, p.slug, ["S6"], user(p.pm), "Ready", today=date_today())
    assert many == [{"supplier_code": "S6", "status": "refused", "reason": many[0]["reason"]}]
    assert "segregation of duties" in many[0]["reason"]


def test_given_another_person_checked_the_identity_when_the_activator_activates_then_it_goes_live(
    people: People,  # noqa: F811
) -> None:
    p = people
    proof = _unchecked(p)
    assert _check(p, p.plant, proof) == 200

    done = client.post(
        "/api/suppliers/S6/activate",
        json={"reason": "Ready"},
        headers=p.h(p.pm, "Approver"),
    )

    assert done.status_code == 200 and done.json()["status"] == "active"


def test_given_unchecked_supplier_when_the_activator_reads_the_lists_then_it_waits_with_the_other_checker(
    people: People,  # noqa: F811
) -> None:
    p = people
    _unchecked(p)
    today = date_today()

    activator = supplier_status.onboarding_queue(p.db, p.pm, today)
    checker = supplier_status.onboarding_queue(p.db, p.plant, today)

    assert "S6" not in {r["id"] for r in activator["to_verify"]}  # the checks are not the Manager's
    assert "S6" in {r["id"] for r in checker["to_verify"]}  # they wait with whoever does the checks
    s6 = next(r for r in activator["to_activate"] if r["id"] == "S6")
    assert s6["ready_to_activate"] is False  # nor is the activation offered before the checks pass
    inbox = client.get("/api/approvals", headers=p.h(p.pm, "Approver"))
    assert inbox.status_code == 200, inbox.text
    assert "S6" not in {r["ref"] for r in inbox.json()["rows"] if r["type"] == "supplier"}


def date_today() -> date:
    return business_today()


# ---- approval limits on the value before GST ------------------------------------------------------------------------


def _taxed_item(db: Session) -> None:
    """An item at 18% GST, so an order of Rs 90,000 before GST is Rs 1,06,200 with it."""
    db.execute(
        text(
            "insert into item (code, name, category_code, base_uom, purchase_uom, active, stocked, standard_price, "
            "gst_rate_before, gst_rate_after) values ('G18', 'Taxed part', 'C1', 'NOS', 'NOS', true, true, 1, 18, 18)"
        )
    )
    db.commit()


def test_given_an_order_under_the_buyers_limit_before_gst_but_above_it_with_gst_then_it_is_in_the_buyers_tier(
    tiers: Session,  # noqa: F811
    outbox: Outbox,  # noqa: F811
) -> None:
    _gate(tiers)  # touchless orders go out by themselves
    _taxed_item(tiers)

    po = _order(tiers, "R-GST1", "G18", "1", "90000")

    row = _po(tiers, po)
    assert row["taxable"] == Decimal("90000.00") and row["total"] > Decimal("100000.00")
    assert row["rule_code"] == "PO-01" and row["approval_tier"] == "buyer" and row["touchless"] is True


def test_given_orders_at_the_buyers_limit_before_gst_then_the_paisa_above_it_goes_to_the_approver(
    tiers: Session,  # noqa: F811
    outbox: Outbox,  # noqa: F811
) -> None:
    _gate(tiers)
    tiers.execute(  # a second zero-rated part, so each order has its own contract price
        text(
            "insert into item (code, name, category_code, base_uom, purchase_uom, active, stocked, standard_price, "
            "gst_rate_before, gst_rate_after) values ('Z2', 'Zero-rated part 2', 'C1', 'NOS', 'NOS', true, true, 1, 0, 0)"
        )
    )
    tiers.commit()

    at_limit = _po(tiers, _order(tiers, "R-GST2", "Z", "1", "100000.00"))
    above = _po(tiers, _order(tiers, "R-GST3", "Z2", "1", "100000.01"))

    assert (at_limit["rule_code"], at_limit["touchless"]) == ("PO-01", True)
    assert above["taxable"] == Decimal("100000.01")
    assert (above["rule_code"], above["status"]) == ("PO-02", "submitted")


def test_given_an_order_waiting_for_the_approver_then_the_inbox_and_its_page_show_the_value_before_gst(
    tiers: Session,  # noqa: F811
    outbox: Outbox,  # noqa: F811
) -> None:
    logins = _logins(tiers)
    _gate(tiers, "propose")  # not touchless: a person approves it
    _taxed_item(tiers)
    po = _order(tiers, "R-GST4", "G18", "1", "90000")
    headers = _headers(tiers.info["slug"], logins["procurement"], "Approver")

    rows = client.get("/api/approvals", headers=headers).json()["rows"]
    page = client.get(f"/api/approvals/decision/purchase_order/{po}", headers=headers).json()
    listed = next(r for r in client.get("/api/purchase-orders", headers=headers).json() if r["id"] == po)

    assert next(r for r in rows if r["ref"] == po)["value"] == "90000.00"
    assert page["value"] == "90000.00" and page["facts"][1]["money"] == "90000.00"
    assert "buyer's limit" in page["why"]  # within the buyer's tier before GST, sent up because it is not touchless
    assert listed["taxable"] == "90000.00" and listed["amount"] == "106200.00"
