"""The History tab of every record type: one line for each recorded step, oldest first, who did it ("Automated action"
for the system), the same JSON shape the order, quotation and invoice timelines return, and a read refused to a person
without the permission that reads the record."""

import uuid
from datetime import date
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_invoices import ledger  # noqa: F401 - fixture
from test_material_requests import MO1, _orders
from test_orders import _headers, _logins, shop  # noqa: F401 - fixtures
from test_payments import _due_on, _people, _two_suppliers
from test_payments import _propose as _propose_run
from test_receiving import _receive, _sent, store  # noqa: F401 - fixtures
from test_service_entry import _confirm, _service_po, svc  # noqa: F401 - fixtures
from test_sourcing import PASSWORD, Outbox, db, outbox  # noqa: F401 - fixtures
from test_stock_check_d5 import NEED, tenant, world  # noqa: F401 - fixtures
from test_stock_check_d5 import _id as _check_id
from test_supplier_returns import _blocked, _return

from p2p.invoices import runs
from p2p.main import app
from p2p.platform import audit, routing, suppliers, tenants, users
from p2p.platform.sod import user
from p2p.receiving import returns
from p2p.requests import material, stock_check

client = TestClient(app)
AUTOMATED = "Automated action"
TODAY = date(2026, 11, 6)


def _events(headers: dict[str, str], path: str) -> list[dict[str, Any]]:
    reply = client.get(path, headers=headers)
    assert reply.status_code == 200, reply.text
    return reply.json()["events"]


def _oldest_first(events: list[dict[str, Any]]) -> None:
    """The shape DocTimeline reads, in order, with the star only on the system's steps."""
    assert events == sorted(events, key=lambda e: e["at"])
    assert all(e["who"] for e in events)
    assert all((e["who"] == AUTOMATED) == e["automated"] for e in events)


def _refused(headers: dict[str, str], path: str) -> None:
    assert client.get(path, headers=headers).status_code == 403


def test_goods_receipt_history_is_oldest_first_with_the_storekeeper_shown(store: Session, outbox: Outbox) -> None:  # noqa: F811
    po_no, logins = _sent(store)
    receipt = _receive(store, po_no, "10", user=logins["store"]).no
    slug = store.info["slug"]

    events = _events(_headers(slug, logins["buyer"], "Buyer"), f"/api/receipts/{receipt}/timeline")

    _oldest_first(events)
    assert events[0]["what"].startswith("Received ")
    assert events[0]["who"] == "Store Gita" and not events[0]["automated"]
    _refused(_headers(slug, logins["keeper"], "Requester"), f"/api/receipts/{receipt}/timeline")
    assert (
        client.get("/api/receipts/GRN-NOPE/timeline", headers=_headers(slug, logins["buyer"], "Buyer")).status_code
        == 404
    )


def test_a_goods_receipt_of_another_company_is_not_found(store: Session, outbox: Outbox, control_db: str) -> None:  # noqa: F811
    po_no, logins = _sent(store)
    receipt = _receive(store, po_no, "10", user=logins["store"]).no
    other = "oth" + uuid.uuid4().hex[:8]
    assert tenants.create_tenant(other, load_reference=False).ok
    try:
        with routing.engine_for(other).connect() as connection:
            found = connection.execute(text("select 1 from goods_receipt where no = :n"), {"n": receipt}).first()
        assert found is None
    finally:
        routing.clear_engine_cache()
        tenants.drop_tenant(other)


def test_payment_run_history_shows_the_run_and_its_cancellation_by_the_system(ledger: Session, outbox: Outbox) -> None:  # noqa: F811
    finance, _, _ = _people(ledger)
    _, invoice_no = _two_suppliers(ledger)
    _due_on(ledger, invoice_no, date(2026, 11, 12))
    run_no = _propose_run(ledger, finance)
    runs.lapse(ledger, date(2026, 11, 7))  # the daily job cancels a run not filed on its date
    slug = ledger.info["slug"]

    events = _events(_headers(slug, finance, "Finance"), f"/api/payment-runs/{run_no}/timeline")

    _oldest_first(events)
    assert events[0]["what"].startswith("Prepared the payment run")
    assert events[0]["who"] == "A Finance" and not events[0]["automated"]
    lapse = next(e for e in events if e["what"].startswith("Cancelled"))
    assert lapse["automated"] and lapse["who"] == AUTOMATED
    _refused(_headers(slug, _logins(ledger)["keeper"], "Requester"), f"/api/payment-runs/{run_no}/timeline")


def test_material_request_history_names_the_system_that_raised_it(world: Any) -> None:
    _orders(world, {"MO-1": (NEED, MO1)})
    mr_no = world.db.execute(text("select no from material_request order by no limit 1")).scalar_one()

    events = _events(world.headers("store", "Store"), f"/api/material-requests/{mr_no}/timeline")

    _oldest_first(events)
    assert events[0]["what"].startswith("Created the material request")
    assert events[0]["automated"] and events[0]["who"] == AUTOMATED  # the ERP demand import raised it
    _refused(world.headers("ap", "AP"), f"/api/material-requests/{mr_no}/timeline")


def test_service_entry_history_is_read_by_its_confirmer_and_refused_to_others(svc: Session, outbox: Outbox) -> None:  # noqa: F811
    po_no, logins = _service_po(svc)
    entry = _confirm(svc, po_no, logins["keeper"]).no
    slug = svc.info["slug"]

    events = _events(_headers(slug, logins["keeper"], "Requester"), f"/api/services/entries/{entry}/timeline")

    _oldest_first(events)
    assert events[0]["what"].startswith("Confirmed ")
    assert events[0]["who"] == "Keeper Mahesh" and not events[0]["automated"]
    _refused(_headers(slug, logins["stores"], "Approver"), f"/api/services/entries/{entry}/timeline")


def test_return_to_supplier_history_shows_the_supplier_mail_as_the_systems_step(store: Session, outbox: Outbox) -> None:  # noqa: F811
    _, logins, hold = _blocked(store)
    no = _return(store, hold, "2")
    returns.dispatch(store, store.info["slug"], no, logins["cfo"], "RDC-11", "MH 14 XX 0000", as_of=TODAY)
    slug = store.info["slug"]

    events = _events(_headers(slug, logins["buyer"], "Buyer"), f"/api/returns/{no}/timeline")

    _oldest_first(events)
    assert any(e["what"].startswith("Created the return") for e in events)
    assert any(e["what"].startswith("Dispatched") for e in events)
    mail = next(e for e in events if e["what"].startswith("Emailed the supplier"))
    assert mail["automated"] and mail["who"] == AUTOMATED
    _refused(_headers(slug, logins["keeper"], "Requester"), f"/api/returns/{no}/timeline")


def test_supplier_bank_change_history_marks_the_automatic_supersede(shop: Session) -> None:  # noqa: F811
    logins = _logins(shop)
    slug = shop.info["slug"]
    first = suppliers.submit_bank(
        shop, slug, "S1", user(logins["buyer"]), "1234567890", "HDFC0000001", "New account", channel="staff"
    )["candidate_id"]
    suppliers.submit_bank(
        shop, slug, "S1", user(logins["buyer"]), "1234567891", "HDFC0000001", "Corrected account", channel="staff"
    )

    events = _events(_headers(slug, logins["buyer"], "Buyer"), f"/api/supplier-bank-changes/{first}/timeline")

    _oldest_first(events)
    assert events[0]["what"].startswith("New bank account")
    assert events[0]["who"] == "A Buyer" and not events[0]["automated"]
    superseded = next(e for e in events if e["what"].startswith("Superseded"))
    assert superseded["automated"] and superseded["who"] == AUTOMATED
    _refused(_headers(slug, logins["keeper"], "Requester"), f"/api/supplier-bank-changes/{first}/timeline")


def test_stock_check_history_shows_the_systems_proposal_and_the_storekeepers_confirmation(world: Any) -> None:
    _orders(world, {"MO-1": (NEED, MO1)})
    material.store_check(world.db, audit.SYSTEM, tenant=world.slug)  # the scheduled run
    proposal = stock_check.pending(world.db)[0]
    no = str(proposal["no"])
    stock_check.confirm(world.db, user(world.uid("store")), _check_id(world, no), tenant=world.slug)

    events = _events(world.headers("store", "Store"), f"/api/store-checks/{no}/timeline")

    _oldest_first(events)
    proposed = next(e for e in events if e["what"].startswith("Sent to Stores"))
    assert proposed["automated"] and proposed["who"] == AUTOMATED
    confirmed = next(e for e in events if e["what"].startswith("Confirmed"))
    assert not confirmed["automated"] and confirmed["who"]
    _refused(world.headers("ap", "AP"), f"/api/store-checks/{no}/timeline")


def test_purchase_request_history_is_oldest_first_and_refused_without_the_permission(
    shop: Session, outbox: Outbox
) -> None:  # noqa: F811
    shop.execute(text("update item set stocked = false where code = 'A'"))
    shop.commit()
    logins = _logins(shop)
    slug = shop.info["slug"]
    headers = _headers(slug, logins["keeper"], "Requester")
    made = client.post(
        "/api/requisitions",
        headers=headers,
        json={
            "location": "WH-BLR",
            "need_by": "2026-11-20",
            "reason": "Repair the press",
            "lines": [{"item_code": "A", "qty": "2"}],
        },
    )
    assert made.status_code == 200, made.text
    no = made.json()["id"]

    events = _events(headers, f"/api/requests/{no}/timeline")

    _oldest_first(events)
    assert events[0]["what"].startswith("Created the purchase request")
    assert events[0]["who"] and not events[0]["automated"]
    nobody = users.create_user(slug, f"nobody{shop.info['sfx']}@x.example", PASSWORD, "An AP", "AP")
    _refused(_headers(slug, nobody, "AP"), f"/api/requisitions/{no}/timeline")
