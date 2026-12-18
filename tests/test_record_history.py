"""The History tab of every record type: one line for each recorded step, oldest first, who did it ("Automated action"
for the system), the same JSON shape the order, quotation and invoice timelines return, and a read refused to a person
without the permission that reads the record."""

import uuid
from collections.abc import Iterator
from datetime import date
from decimal import Decimal
from typing import Any

import pytest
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
from test_supplier_returns import _blocked

from p2p.approvals.workflow import org_code_of
from p2p.invoices import runs
from p2p.main import app
from p2p.masters import suppliers
from p2p.platform import audit, permissions, routing, tenants, users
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
    assert events
    assert all(set(e) == {"at", "who", "automated", "what"} for e in events)
    assert events == sorted(events, key=lambda e: e["at"])
    assert all(e["who"] for e in events)
    assert all((e["who"] == AUTOMATED) == e["automated"] for e in events)


def _refused(headers: dict[str, str], path: str) -> None:
    assert client.get(path, headers=headers).status_code == 403


@pytest.fixture(scope="module")
def elsewhere(control_db: str) -> Iterator[dict[str, str]]:
    """Another company, with one person who holds every permission any History tab asks for: so a 404 on a record of
    the first company means the record is not found there, not that the person was refused."""
    slug = "oth" + uuid.uuid4().hex[:8]
    assert tenants.create_tenant(slug, load_reference=False).ok
    try:
        uid = users.create_user(
            slug, f"all.{uuid.uuid4().hex[:6]}@x.example", "correct horse battery", "All", "Requester"
        )
        wanted = {
            *permissions.SCREENS["receiving"],
            *permissions.SCREENS["requests"],
            *permissions.SCREENS["payments"],
            "stock.view",
            "material.manage",
            "mrp.release",
            "supplier.verify_bank",
            "supplier.propose",
        }
        with Session(routing.engine_for(slug)) as db:
            db.execute(text("delete from user_role where user_id = :u"), {"u": uid})
            db.execute(text("insert into user_role (user_id, role) values (:u, 'all-history')"), {"u": uid})
            for action in sorted(wanted):
                db.execute(text("insert into role_permission (role, action) values ('all-history', :a)"), {"a": action})
            # a bank change is read by Finance only: the role named Finance holding supplier.verify_bank
            db.execute(text("insert into user_role (user_id, role) values (:u, 'Finance')"), {"u": uid})
            db.execute(
                text(
                    "insert into role_permission (role, action) values ('Finance', 'supplier.verify_bank') "
                    "on conflict do nothing"
                )
            )
            db.commit()
        yield _headers(slug, uid, "Requester")
    finally:
        routing.clear_engine_cache()
        tenants.drop_tenant(slug)


def _not_found_elsewhere(other: dict[str, str], path: str) -> None:
    """The same path asked by a person of another company: each company has its own database, so it is not there."""
    reply = client.get(path, headers=other)
    assert reply.status_code == 404, reply.text
    assert "not found" in reply.json()["detail"]


def test_goods_receipt_history_is_oldest_first_with_the_storekeeper_shown(
    store: Session, outbox: Outbox, elsewhere: dict[str, str]
) -> None:  # noqa: F811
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
    _not_found_elsewhere(elsewhere, f"/api/receipts/{receipt}/timeline")


def test_payment_run_history_shows_the_run_and_its_cancellation_by_the_system(
    ledger: Session, outbox: Outbox, elsewhere: dict[str, str]
) -> None:  # noqa: F811
    finance, _, _ = _people(ledger)
    _, invoice_no = _two_suppliers(ledger)
    keeper = ledger.info["flow_logins"]["keeper"]  # a requester: no right to read payments
    _due_on(ledger, invoice_no, date(2026, 11, 12))
    run_no = _propose_run(ledger, finance)
    runs.lapse(ledger, date(2026, 11, 7))  # the daily job cancels a run not filed on its date
    slug = ledger.info["slug"]

    events = _events(_headers(slug, finance, "Finance"), f"/api/payment-runs/{run_no}/timeline")

    _oldest_first(events)
    assert events[0]["what"].startswith("Prepared the payment run")
    assert events[0]["who"] == "A Finance" and not events[0]["automated"]
    cancelled = [e for e in events if e["what"].startswith("Cancelled")]
    assert len(cancelled) == 1  # the cancel and the lapse are one step, said once
    assert cancelled[0]["automated"] and cancelled[0]["who"] == AUTOMATED
    assert "not filed on its date" in cancelled[0]["what"]
    _refused(_headers(slug, keeper, "Requester"), f"/api/payment-runs/{run_no}/timeline")
    _not_found_elsewhere(elsewhere, f"/api/payment-runs/{run_no}/timeline")
    # the same keys as the invoice's own timeline, which the same screen component draws
    invoice = client.get(f"/api/invoices/{invoice_no}/timeline", headers=_headers(slug, finance, "Finance"))
    assert invoice.status_code == 200, invoice.text
    assert set(invoice.json()) == {"events"}
    assert {tuple(sorted(e)) for e in invoice.json()["events"]} == {tuple(sorted(e)) for e in events}


def test_material_request_history_names_the_system_that_raised_it(world: Any, elsewhere: dict[str, str]) -> None:
    _orders(world, {"MO-1": (NEED, MO1)})
    mr_no = world.db.execute(text("select no from material_request order by no limit 1")).scalar_one()

    events = _events(world.headers("store", "Store"), f"/api/material-requests/{mr_no}/timeline")

    _oldest_first(events)
    assert events[0]["what"].startswith("Created the material request")
    assert events[0]["automated"] and events[0]["who"] == AUTOMATED  # the ERP demand import raised it
    _refused(world.headers("ap", "AP"), f"/api/material-requests/{mr_no}/timeline")
    _not_found_elsewhere(elsewhere, f"/api/material-requests/{mr_no}/timeline")


def test_a_requester_reads_the_history_of_a_material_request_they_asked_for_by_hand_only(world: Any) -> None:
    # given a material request raised from a production order, recorded against a person who may read only their own
    _orders(world, {"MO-1": (NEED, MO1)})
    mr_no = world.db.execute(text("select no from material_request order by no limit 1")).scalar_one()
    tag = uuid.uuid4().hex[:6]
    email = f"own.{tag}@{world.login_domain}"
    uid = users.create_user(world.slug, email, "correct horse battery", "Own Requester", "Requester")
    db = world.db
    db.execute(
        text("insert into org_user (code, name, designation, email, active) values (:c, 'Own', 'Fitter', :e, true)"),
        {"c": f"OWN{tag}", "e": email},
    )
    db.execute(text("delete from user_role where user_id = :u"), {"u": uid})
    db.execute(text("insert into user_role (user_id, role) values (:u, 'own-only')"), {"u": uid})
    db.execute(
        text(
            "insert into role_permission (role, action) values ('own-only', 'request.view_own') on conflict do nothing"
        )
    )
    db.execute(text("update material_request set requested_by = :c where no = :n"), {"c": f"OWN{tag}", "n": mr_no})
    db.commit()
    headers = _headers(world.slug, uid, "Requester")

    # then its history is not found, as the requester's own page does not show it
    assert client.get(f"/api/material-requests/mine/{mr_no}", headers=headers).status_code == 404
    assert client.get(f"/api/material-requests/{mr_no}/timeline", headers=headers).status_code == 404

    # and when it is one they asked for by hand, they read it
    db.execute(text("update material_request set source_kind = 'manual' where no = :n"), {"n": mr_no})
    db.commit()
    assert client.get(f"/api/material-requests/{mr_no}/timeline", headers=headers).status_code == 200


def test_service_entry_history_is_read_by_its_confirmer_and_refused_to_others(
    svc: Session, outbox: Outbox, elsewhere: dict[str, str]
) -> None:  # noqa: F811
    po_no, logins = _service_po(svc)
    entry = _confirm(svc, po_no, logins["keeper"]).no
    slug = svc.info["slug"]

    events = _events(_headers(slug, logins["keeper"], "Requester"), f"/api/services/entries/{entry}/timeline")

    _oldest_first(events)
    assert events[0]["what"].startswith("Confirmed ")
    assert events[0]["who"] == "Keeper Mahesh" and not events[0]["automated"]
    _refused(_headers(slug, logins["stores"], "Approver"), f"/api/services/entries/{entry}/timeline")
    _not_found_elsewhere(elsewhere, f"/api/services/entries/{entry}/timeline")

    # when the confirmer may read their own requests only at another place, the entry is not found, like its siblings
    svc.execute(text("update user_role set scope_location = 'NOWHERE' where user_id = :u"), {"u": logins["keeper"]})
    svc.commit()
    reply = client.get(f"/api/services/entries/{entry}/timeline", headers=_headers(slug, logins["keeper"], "Requester"))
    assert reply.status_code == 404 and "not found" in reply.json()["detail"]


def test_return_to_supplier_history_shows_the_supplier_mail_as_the_systems_step(
    store: Session, outbox: Outbox, elsewhere: dict[str, str]
) -> None:  # noqa: F811
    _, logins, hold = _blocked(store)
    no = returns.create(
        store,
        store.info["slug"],
        logins["keeper"],
        "Cracked seals go back",
        [returns.ReturnLineIn(hold, Decimal("2"))],
        as_of=TODAY,
    ).no
    returns.dispatch(store, store.info["slug"], no, logins["cfo"], "RDC-11", "MH 14 XX 0000", as_of=TODAY)
    slug = store.info["slug"]

    events = _events(_headers(slug, logins["buyer"], "Buyer"), f"/api/returns/{no}/timeline")

    _oldest_first(events)
    created = next(e for e in events if e["what"].startswith("Created the return"))
    assert created["who"] == "Keeper Mahesh" and not created["automated"]
    assert any(e["what"].startswith("Dispatched") for e in events)
    mail = next(e for e in events if e["what"].startswith("Emailed the supplier"))
    assert mail["automated"] and mail["who"] == AUTOMATED
    _refused(_headers(slug, logins["keeper"], "Requester"), f"/api/returns/{no}/timeline")
    _not_found_elsewhere(elsewhere, f"/api/returns/{no}/timeline")


def test_supplier_bank_change_history_marks_the_automatic_supersede(shop: Session, elsewhere: dict[str, str]) -> None:  # noqa: F811
    logins = _logins(shop)
    slug = shop.info["slug"]
    finance = users.create_user(slug, f"fin{shop.info['sfx']}@x.example", PASSWORD, "Fin Asha", "Finance")
    first = suppliers.submit_bank(
        shop, slug, "S1", user(logins["buyer"]), "1234567890", "HDFC0000001", "New account", channel="staff"
    )["candidate_id"]
    second = suppliers.submit_bank(
        shop, slug, "S1", user(logins["buyer"]), "1234567891", "HDFC0000001", "Corrected account", channel="staff"
    )["candidate_id"]

    events = _events(_headers(slug, finance, "Finance"), f"/api/supplier-bank-changes/{first}/timeline")

    _oldest_first(events)
    assert events[0]["what"].startswith("New bank account")
    assert events[0]["who"] == "A Buyer" and not events[0]["automated"]
    superseded = next(e for e in events if e["what"].startswith("Superseded"))
    assert superseded["automated"] and superseded["who"] == AUTOMATED
    # read as the candidate's own review is: by Finance only, so not by the buyer who asked for it
    _refused(_headers(slug, logins["buyer"], "Buyer"), f"/api/supplier-bank-changes/{first}/timeline")
    _refused(_headers(slug, logins["keeper"], "Requester"), f"/api/supplier-bank-changes/{first}/timeline")
    _not_found_elsewhere(elsewhere, f"/api/supplier-bank-changes/{first}/timeline")

    # when Finance rejects the second with the account number in the reason, the history keeps the number out
    suppliers.reject_candidate(shop, "S1", second, finance, "1234567891 is not the account on the letter")
    shop.commit()
    rejected = _events(_headers(slug, finance, "Finance"), f"/api/supplier-bank-changes/{second}/timeline")
    assert all("1234567891" not in e["what"] for e in rejected)
    assert any(e["what"] == "Rejected the bank change: **** is not the account on the letter" for e in rejected)


def test_stock_check_history_shows_the_systems_proposal_and_the_storekeepers_confirmation(
    world: Any, elsewhere: dict[str, str]
) -> None:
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
    _not_found_elsewhere(elsewhere, f"/api/store-checks/{no}/timeline")


def test_purchase_request_history_is_oldest_first_and_refused_without_the_permission(
    shop: Session, outbox: Outbox, elsewhere: dict[str, str]
) -> None:  # noqa: F811
    shop.execute(text("update item set stocked = false where code = 'A'"))
    shop.commit()
    logins = _logins(shop)
    slug = shop.info["slug"]
    # a person's request needs a cost centre to charge: one for the keeper's department at the place
    department = shop.execute(
        text("select department_code from org_user where code = :c"), {"c": org_code_of(shop, logins["keeper"])}
    ).scalar()
    shop.execute(
        text(
            "insert into cost_centre (code, name, department_code, location_code, active) "
            "values ('CC-KEEP', 'Keeper', :d, 'WH-BLR', true) on conflict (code) do nothing"
        ),
        {"d": department},
    )
    shop.commit()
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
    _not_found_elsewhere(elsewhere, f"/api/requests/{no}/timeline")
    # another requester, who may read only their own requests, does not find it, as on the request's own page
    other = users.create_user(slug, f"other{shop.info['sfx']}@x.example", PASSWORD, "Other Requester", "Requester")
    for path in (f"/api/requisitions/{no}", f"/api/requisitions/{no}/timeline", f"/api/requests/{no}/timeline"):
        assert client.get(path, headers=_headers(slug, other, "Requester")).status_code == 404, path
