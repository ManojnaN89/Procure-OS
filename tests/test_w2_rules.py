"""Round 2, wave 2 rules (owner, 11 Dec): a new supplier reaches the activator only once its checks pass and the person
who checked its identity never activates it; approval limits on the value before GST; plain rule words; budget periods
by quarter; the Manager's "award to recommended instead"; and "Coming up" on the dashboards."""

from datetime import date

from sqlalchemy import text
from test_autopilot_supplier_controls import People, client, people  # noqa: F401 - fixture
from test_prospects import _proof
from test_sourcing import db  # noqa: F401 - fixture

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
