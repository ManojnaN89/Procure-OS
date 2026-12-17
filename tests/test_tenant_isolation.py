"""Tenant and permission isolation for receiving, invoices and payments. Block 9 (9.10.11): company A's receipts, goods above an
order, returns and claims are not company B's. Block 10: a bill is seen only by those who may see invoices or are named
on it, and one company never reads another's bill, rule or key.
"""

import uuid
from collections.abc import Iterator
from datetime import date
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_invoices import ledger  # noqa: F401 - fixtures
from test_non_po_invoices import _enter, bills  # noqa: F401 - fixtures
from test_orders import _ordered, shop  # noqa: F401 - fixture
from test_payments import _people, _propose, _two_suppliers
from test_receiving import TODAY, _receive, _sent, store  # noqa: F401 - fixtures
from test_sourcing import PASSWORD, Outbox, _headers, db, outbox  # noqa: F401 - fixtures

from p2p.invoices import gstr2b
from p2p.invoices import service as invoices
from p2p.main import app
from p2p.platform import routing, tenants, users
from p2p.receiving import quality, returns

D = Decimal
client = TestClient(app)


def test_a_buyer_in_another_tenant_cannot_read_the_rfq_or_po_recommendation(shop: Session, outbox: Outbox) -> None:
    # Given an RFQ award and the order it produced in the first tenant
    _, rfq_no, orders = _ordered(shop, outbox)
    slug = "w" + uuid.uuid4().hex[:8]
    assert tenants.create_tenant(slug, load_reference=False).ok
    try:
        buyer = users.create_user(slug, f"buyer-{slug}@x.example", PASSWORD, "Buyer", "Buyer")
        headers = _headers(slug, buyer, "Buyer")
        # When a buyer from a second tenant guesses the references
        rfq = client.get(f"/api/rfqs/{rfq_no}", headers=headers)
        po = client.get(f"/api/purchase-orders/{orders.pos[0]}", headers=headers)
        # Then neither read can disclose the first tenant's recommendation
        assert rfq.status_code == po.status_code == 404
    finally:
        tenants.drop_tenant(slug)


def test_a_company_sees_only_its_own_receipts_excess_returns_and_claims(store: Session, outbox: Outbox) -> None:  # noqa: F811
    po_no, _ = _sent(store)
    gr = _receive(store, po_no, "10").no
    held = quality.hold(store, store.info["slug"], 1, "A", "WH-BLR", D("2"), "blocked", "Dented")
    made = returns.create(
        store, store.info["slug"], 1, "Goes back",
        [returns.ReturnLineIn(held.hold_id, D("2"), gr_no=gr, po_line_no=1)], as_of=TODAY,
    )  # fmt: skip
    excess_id = store.execute(
        text(
            "insert into receipt_excess (gr_no, po_no, po_line_no, qty, uom) values (:g, :p, 1, 1, 'NOS') returning id"
        ),
        {"g": gr, "p": po_no},
    ).scalar_one()
    store.commit()

    other = "q" + uuid.uuid4().hex[:8]
    assert tenants.create_tenant(other, load_reference=False).ok
    stranger = users.create_user(other, f"store{store.info['sfx']}@y.example", PASSWORD, "Elsewhere", "Store")
    stranger_buyer = users.create_user(
        other, f"buyer{store.info['sfx']}@y.example", PASSWORD, "Elsewhere Buyer", "Buyer"
    )
    h = _headers(other, stranger, "Store")
    h_buyer = _headers(other, stranger_buyer, "Buyer")

    assert client.get(f"/api/receipts/{gr}", headers=h).status_code == 404
    assert client.get(f"/api/returns/{made.no}", headers=h).status_code == 404
    assert client.get("/api/returns", headers=h).json() == []
    assert client.get("/api/receipt-excess?open=true", headers=h).json() == []
    assert client.get("/api/recovery-claims", headers=h).status_code in (403, 200)
    if client.get("/api/recovery-claims", headers=h).status_code == 200:
        assert client.get("/api/recovery-claims", headers=h).json() == []
    assert (
        client.post(f"/api/receipt-excess/{excess_id}/return", json={"reason": "not mine"}, headers=h_buyer).status_code
        == 404
    )
    assert client.get("/api/recovery-claims", headers=h_buyer).json() == []
    assert (
        client.post(
            "/api/returns", json={"reason": "not mine", "lines": [{"hold_id": held.hold_id, "qty": "1"}]}, headers=h
        ).status_code
        == 404
    )


def test_p1_a_bill_is_seen_only_by_invoice_people_or_the_people_named_on_it(bills: Session, outbox: Outbox) -> None:  # noqa: F811
    slug, sfx = bills.info["slug"], bills.info["sfx"]
    ap = bills.info["bills"]["ap"]
    named = bills.info["bills"]["owner"]  # U4, the cost centre's owner and the bill's authoriser
    bills.execute(text("insert into org_user (code, name, designation, department_code, email, active) values ('U8', 'Store Person', 'Storekeeper', 'LOG', :e, true)"), {"e": f"store2{sfx}@x.example"})  # fmt: skip
    bills.commit()
    store_user = users.create_user(slug, f"store2{sfx}@x.example", PASSWORD, "Store Person", "Store")
    bills.execute(text("insert into cost_centre (code, name, department_code, location_code, owner_user, active) values ('CC-MNT', 'Maintenance', 'LOG', 'PLT-CKN', 'U2', true)"))  # fmt: skip
    bills.commit()
    first = _enter(bills, number="SNL/2627/0458", on=date(2026, 11, 23))
    other = _enter(bills, number="SNL/2627/0459", on=date(2026, 11, 23), cost_centre="CC-MNT", taxable="12000.00")

    assert client.get(f"/api/invoices/{first.no}", headers=_headers(slug, ap, "AP")).status_code == 200
    options = client.get("/api/invoices/non-po/options?supplier=S1", headers=_headers(slug, ap, "AP"))
    assert options.status_code == 200 and [o["category"] for o in options.json()] == ["UTL"]
    assert client.get("/api/invoice-drafts", headers=_headers(slug, ap, "AP")).status_code == 200
    assert client.get(f"/api/invoices/{first.no}", headers=_headers(slug, named, "Requester")).status_code == 200
    assert client.get(f"/api/invoices/{other.no}", headers=_headers(slug, named, "Requester")).status_code == 403
    assert client.get(f"/api/invoices/{first.no}", headers=_headers(slug, store_user, "Store")).status_code == 403
    assert client.get("/api/invoice-drafts", headers=_headers(slug, store_user, "Store")).status_code == 403
    assert client.get("/api/invoices", headers=_headers(slug, store_user, "Store")).status_code == 403


def test_t1_another_company_has_no_apex_bill_and_no_apex_rule(bills: Session) -> None:  # noqa: F811
    slug = "t" + uuid.uuid4().hex[:8]
    assert tenants.create_tenant(slug, load_reference=False).ok
    try:
        with Session(routing.engine_for(slug)) as other:
            with pytest.raises(invoices.InvoiceError, match="supplier SUP-010 does not exist"):
                invoices.enter_invoice(
                    other,
                    invoices.InvoiceIn(
                        supplier_code="SUP-010",
                        supplier_invoice_no="SNL/2627/0458",
                        invoice_date=date(2026, 11, 23),
                        kind="non_po",
                        category_code="UTL",
                        cost_centre_code="CC-ADM",
                        lines=[invoices.InvLine(None, None, Decimal("1"), Decimal("100"))],
                    ),
                    1,
                )
            assert other.execute(text("select count(*) from non_po_rule")).scalar_one() == 0
            assert other.execute(text("select count(*) from invoice")).scalar_one() == 0
    finally:
        routing.clear_engine_cache()
        tenants.drop_tenant(slug)


def test_a_run_of_one_company_is_404_in_another_and_no_rows_are_shared(
    ledger: Session, outbox: Outbox, control_db: str
) -> None:  # noqa: F811
    # given a run in the first company, when a person of a second company asks for it,
    # then it is not there, and the second company has no payment, tax or advance row
    finance, _, _ = _people(ledger)
    _, inv_no = _two_suppliers(ledger)
    ledger.execute(
        text("update invoice set due_date = '2026-11-12', pay_by = '2026-11-12' where no = :n"), {"n": inv_no}
    )
    ledger.commit()
    run_no = _propose(ledger, finance, date(2026, 11, 12))
    slug = "b" + uuid.uuid4().hex[:8]
    assert tenants.create_tenant(slug, load_reference=False).ok
    other = users.create_user(slug, f"fin{slug}@x.example", PASSWORD, "Other Finance", "Finance")
    try:
        headers = _headers(slug, other, "Finance")
        assert client.get(f"/api/payment-runs/{run_no}", headers=headers).status_code == 404
        session = Session(routing.engine_for(slug))
        try:
            for table in ("payment_run", "payment", "payment_allocation", "tds_entry", "advance_request", "advance"):
                assert session.execute(text(f"select count(*) from {table}")).scalar_one() == 0  # noqa: S608 - fixed names
        finally:
            session.close()
        assert ledger.execute(text("select count(*) from payment_run where no = :r"), {"r": run_no}).scalar_one() == 1
    finally:
        routing.clear_engine_cache()
        tenants.drop_tenant(slug)


@pytest.fixture
def two(control_db: str) -> Iterator[tuple[str, str, Session, Session]]:
    made = []
    for _ in range(2):
        slug = "t" + uuid.uuid4().hex[:8]
        assert tenants.create_tenant(slug, load_reference=False).ok
        made.append(slug)
    a, b = made
    try:
        with Session(routing.engine_for(a)) as one, Session(routing.engine_for(b)) as two:
            yield a, b, one, two
    finally:
        routing.clear_engine_cache()


def test_given_two_companies_when_each_keeps_a_close_record_then_neither_sees_the_other(
    two: tuple[str, str, Session, Session],
) -> None:
    _a, _b, one, _two = two
    one.execute(
        text(
            "insert into gstr2b_import (gstin, period, file_hash, imported_by) values ('29AAAAA0000A1Z5', '2026-10', 'h1', '1')"
        )
    )
    one.execute(
        text("insert into price_measure (measure, part, source_type, source_ref, on_date, period, reference, amount) "
             "values ('ppv', 'invoice', 'invoice_line', 'PI-1', '2026-10-05', '2026-10', 'standard v1', 100)")
    )  # fmt: skip
    one.execute(text("insert into period_close (period, closed_by, reason) values ('2026-10', 'U05', 'month end')"))
    one.commit()

    assert len(gstr2b.current(one)) == 1
    assert gstr2b.current(_two) == []
    assert one.execute(text("select count(*) from price_measure")).scalar_one() == 1
    assert _two.execute(text("select count(*) from price_measure")).scalar_one() == 0
    assert _two.execute(text("select count(*) from period_close")).scalar_one() == 0
    assert _two.execute(text("select count(*) from gstr2b_import")).scalar_one() == 0
