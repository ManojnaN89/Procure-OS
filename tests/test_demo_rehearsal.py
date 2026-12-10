"""Apex rehearsal regressions across the ERP, stores, and requisition screens."""

from collections.abc import Iterator
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from test_material_requests import (
    MO1,
    Apex,
    _orders,
    _set_stock,
    apex,  # noqa: F401 - fixture
    apex_company,
    clear_apex_demand,
    company,  # noqa: F401 - fixture
)
from test_sourcing import outbox  # noqa: F401 - fixture
from test_web_shell import URL, browser, server  # noqa: F401 - fixtures

from p2p.approvals import budget, workflow
from p2p.formulas.calendar import business_today
from p2p.main import app
from p2p.platform import audit, plan_tracker
from p2p.platform.sod import user
from p2p.requests import demand_sources, jobs, stock_check
from p2p.sourcing import service

pytestmark = pytest.mark.shipped_demo  # the company as `demo reset` leaves it

client = TestClient(app)


def _upload(apex: Apex, order: str) -> dict[str, Any]:
    headers = apex.headers("store", "Store")
    for kind, csv in (
        ("production_order", f"order_no,product_code,qty,need_by\n{order},FG-01,50,2026-12-05\n"),
        ("production_order_line", f"order_no,item_code,qty\n{order},RM-06,500\n"),
    ):
        response = client.post(
            f"/api/demand/import/{kind}", headers=headers, files={"file": (f"{kind}.csv", csv, "text/csv")}
        )
        assert response.status_code == 200, response.text
        data = response.json()
        assert data["rejected"] == []
    return data


def _proposed(apex: Apex, mr_no: str) -> str:
    (check,) = stock_check.pending(apex.db, mr_no=mr_no)
    return str(check["no"])


def _confirm(apex: Apex, no: str) -> dict[str, Any]:
    response = client.post(f"/api/store-checks/{no}/confirm", headers=apex.headers("store", "Store"))
    assert response.status_code == 200, response.text
    return response.json()


def test_store_can_confirm_its_erp_upload_but_not_its_own_typed_request(apex: Apex) -> None:
    imported = _upload(apex, "MO-STORE-LOAD")
    (mr_no,) = imported["material_requests"]
    store = apex.uid("store")
    assert (
        apex.db.execute(text("select created_by from material_request where no = :n"), {"n": mr_no}).scalar_one()
        == audit.SYSTEM.identity
    )
    assert apex.db.execute(
        text("select actor_id from audit_event where action = 'demand.import' and entity_id = :id"),
        {"id": str(imported["import_id"])},
    ).scalar_one() == str(store)
    assert _confirm(apex, _proposed(apex, mr_no))["status"] == "confirmed"

    typed = demand_sources.manual(
        apex.db,
        user(store),
        person_code="U02",
        department_code="PRD",
        location_code="PLT-CKN",
        need_by=date(2026, 12, 5),
        lines=[demand_sources.ManualLine("RM-03", Decimal(1), "NOS", Decimal(1))],
        source="Typed in the store",
        today=business_today(),
    )
    apex.db.commit()
    check = stock_check.propose_one(apex.db, user(store), typed.no, tenant=apex.slug)
    assert check
    refused = client.post(f"/api/store-checks/{check}/confirm", headers=apex.headers("store", "Store"))
    assert refused.status_code == 409
    assert "was raised by you" in refused.json()["detail"]


@pytest.mark.parametrize(("submit", "daily"), [(False, False), (False, True), (True, False), (True, True)])
def test_confirmed_shortfall_is_submitted_or_waits_in_the_owners_worklist(
    apex: Apex,
    submit: bool,
    daily: bool,
) -> None:
    keys = ("store_check_submit", "auto_store_check")
    previous = dict(
        apex.db.execute(text("select key, value from org_setting where key = any(:keys)"), {"keys": list(keys)}).all()
    )
    try:
        for key, value in zip(keys, (submit, daily), strict=True):
            apex.db.execute(
                text(
                    "insert into org_setting (key, value) values (:k, :v) on conflict (key) do update set value = excluded.value"
                ),
                {"k": key, "v": str(value).lower()},
            )
        apex.db.commit()
        (mr_no,) = _orders(apex, {"MO-TO-SUBMIT": ("2026-12-05", MO1)}).material_requests
        check_no = _proposed(apex, mr_no)
        scheduled = jobs.run_check(apex.db, apex.slug)
        assert (scheduled is not None) == daily
        assert _proposed(apex, mr_no) == check_no
        confirmed = _confirm(apex, check_no)
        (req_no,) = confirmed["requests"]
        assert confirmed["submission_errors"] == {}
        assert confirmed["next"]["href"] == f"#/track/{mr_no}"
        (destination,) = confirmed["next"]["documents"]
        assert destination["no"] == req_no
        owner = apex.headers("production", "Requester")
        request = client.get(f"/api/requisitions/{req_no}", headers=owner).json()
        assert request["owner_name"] == "Rahul Deshmukh"
        if submit:
            assert request["status"] in {"pending", "approved"}
            assert request["approval"]["can_submit"] is False
            assert destination["stage"] in {"approval", "sourcing"}
            if request["status"] == "pending":
                assert destination["next_owner"] == "Vikram Joshi"
        else:
            assert destination["next_owner"] == "Rahul Deshmukh"
            assert request["status"] == "draft"
            assert request["approval"]["can_submit"] is True
            workspace = client.get("/api/workspace", headers=owner).json()
            assert any(
                row["id"] == req_no
                for section in workspace["sections"]
                if section["key"] == "stock_shortfall_drafts"
                for row in section["rows"]
            )
            listing = client.get("/api/requisitions", headers=owner).json()
            assert any(row["id"] == req_no and row["mine"] and row["needs_me"] for row in listing)
            other = apex.headers("ap", "Requester")
            assert client.post(f"/api/requisitions/{req_no}/submit", headers=other).status_code == 403
            submitted = client.post(f"/api/requisitions/{req_no}/submit", headers=owner)
            assert submitted.status_code == 200, submitted.text
            assert submitted.json()["status"] in {"submitted", "approved"}
    finally:
        apex.db.rollback()
        for key, value in previous.items():
            apex.db.execute(
                text(
                    "insert into org_setting (key, value) values (:k, :v) on conflict (key) do update set value = excluded.value"
                ),
                {"k": key, "v": value},
            )
        apex.db.commit()


@pytest.fixture
def sourcing_apex(control_db: str, tmp_path: Path) -> Iterator[Apex]:
    # An RFQ keeps foreign keys to its request after sending. Isolate the full journey from the shared demand reset.
    with apex_company(tmp_path, separate_logins=True) as seeded:
        clear_apex_demand(seeded)
        # The shipped Autopilot confirms the check and approves the request by itself; this journey is the manual one.
        seeded.db.execute(text("update autopilot_policy_version set enabled = false"))
        seeded.db.commit()
        yield seeded


@pytest.mark.usefixtures("outbox")
def test_erp_order_next_steps_follow_the_draft_approval_and_sent_rfq(sourcing_apex: Apex) -> None:
    apex = sourcing_apex
    (mr_no,) = _orders(apex, {"MO-NEXT": ("2026-12-05", MO1)}).material_requests
    check = _proposed(apex, mr_no)
    (no,) = _confirm(apex, check)["requests"]
    next_draft = plan_tracker.next_step(apex.db, "check", check)
    assert next_draft["stage"] == "request" and "submits" in next_draft["message"]

    submitted = workflow.submit(apex.db, apex.slug, no, user(apex.uid("production")))
    assert submitted.status == "approved"  # a request that came from the ERP needs no approval
    assert not submitted.approvers
    following = plan_tracker.next_step(apex.db, "request", no)
    assert following["stage"] == "rfq"
    sourced = service.source_request(apex.db, apex.slug, no, as_of=business_today())
    # RFQs for categories with only prospects have no send proposal until a buyer invites a supplier.
    rfq = apex.db.execute(
        text(
            "select r.no from rfq r join proposal p on p.id = r.proposal_id "
            "where r.no = any(:nos) and r.status = 'draft' and p.action = 'rfq.send' and p.status = 'pending' "
            "order by r.no limit 1"
        ),
        {"nos": sourced.rfqs},
    ).scalar_one()
    reply = client.post("/api/rfqs/confirm-send", headers=apex.headers("buyer", "Buyer"), json={"rfqs": [rfq]})
    assert reply.status_code == 200, reply.text
    (sent,) = reply.json()["results"]
    assert sent["status"] == "sent" and sent["sent"] > 0, reply.text
    following = plan_tracker.next_step(apex.db, "rfq", rfq)
    assert following["screen"] == f"#/rfqs/{rfq}" and "Suppliers reply" in following["message"]


def test_budget_uses_the_full_request_total_and_identifies_unbudgeted_cartons(apex: Apex) -> None:
    _set_stock(apex, "PK-01", "20")
    (mr_no,) = _orders(apex, {"MO-BUDGET": ("2026-12-05", MO1)}).material_requests
    (no,) = _confirm(apex, _proposed(apex, mr_no))["requests"]
    carton = apex.db.execute(
        text(
            "select line_no, round(qty * est_price, 2) from request_line where request_no = :n and item_code = 'PK-01'"
        ),
        {"n": no},
    ).one()
    apex.db.execute(
        text("update request_line set gl_code = null where request_no = :n and line_no = :l"), {"n": no, "l": carton[0]}
    )
    apex.db.commit()
    workflow.submit(apex.db, apex.slug, no, user(apex.uid("production")))
    shown = client.get(f"/api/requisitions/{no}", headers=apex.headers("production", "Requester")).json()
    assert (
        Decimal(shown["amount"])
        == apex.db.execute(
            text("select sum(round(qty * est_price, 2)) from request_line where request_no = :n"), {"n": no}
        ).scalar_one()
    )
    assert {"line_no": carton[0], "part": None, "amount": str(carton[1]), "reason": "No GL account"} in (
        shown["approval"]["budget_outside"]
    )
    checks = [check.as_json() for check in budget.check_request(apex.db, no, business_today())]
    assert all(check["gl_code"] != "1420" for check in checks)


def test_run_store_check_leaves_existing_pending_checks_and_proposes_only_the_new_one(apex: Apex) -> None:
    first = _upload(apex, "MO-PENDING")
    (pending_mr,) = first["material_requests"]
    old = _proposed(apex, pending_mr)
    (new_mr,) = _orders(apex, {"MO-NEW": ("2026-12-05", [("RM-03", "60")])}).material_requests
    # Model a request whose import ran before proposal creation.
    apex.db.execute(text("delete from stock_check where mr_no = :m"), {"m": new_mr})
    apex.db.commit()
    headers = apex.headers("store", "Store")
    run = client.post("/api/material-requests/check", headers=headers, json={})
    assert run.status_code == 200, run.text
    assert [r["mr_no"] for r in run.json()["proposals"]] == [new_mr]
    assert [(r["mr_no"], r["no"]) for r in run.json()["pending"]] == [(pending_mr, old)]
    assert _proposed(apex, pending_mr) == old
    repeated = client.post("/api/material-requests/check", headers=headers, json={}).json()
    assert repeated["proposals"] == []
    assert {r["mr_no"] for r in repeated["pending"]} == {pending_mr, new_mr}


def test_po_confirmation_due_wording_tracks_the_business_date(browser: Any, server: Any) -> None:
    page = browser.new_page()
    try:
        page.goto(URL)
        po = {
            "status": "sent",
            "sent_at": "2026-12-01",
            "sent_to": "Supplier",
            "version": 1,
            "ack_due_on": "2026-12-03",
            "ack_overdue": False,
        }
        sentence = "po => PurchaseOrdersView.dispatchSentence(po)"
        assert "confirm version 1, due 3 Dec 2026" in page.evaluate(sentence, po)
        assert "overdue" not in page.evaluate(sentence, po)
        po["ack_overdue"] = True
        assert "The supplier is overdue" in page.evaluate(sentence, po)
    finally:
        page.close()


def test_rfq_strip_displays_the_request_number_once(browser: Any, server: Any) -> None:
    page = browser.new_page()
    try:
        page.goto(URL)
        numbers = page.evaluate("""() => {
            const strip = document.createElement("div");
            strip.innerHTML = FlowStrip.plan({ stages: [
                { kind: "request", no: "REQ-7", status: "done", href: "#/requisitions/REQ-7" },
                { kind: "approval", no: "REQ-7", status: "done", href: "#/requisitions/REQ-7" },
                { kind: "rfq", no: "RFQ-5", status: "done", href: "#/rfqs/RFQ-5" },
            ] });
            return [...strip.querySelectorAll(".pfs-meta")].map((node) => node.textContent);
        }""")
        assert numbers.count("REQ-7") == 1
    finally:
        page.close()
