"""Supplier dashboard and email sign-in at the portal boundary."""

import json
from uuid import uuid4

from sqlalchemy import text
from test_supplier_portal import PATH, PROOF, QUOTE_TERMS, START, _invite, _login, client
from test_supplier_portal import (
    portal_world as portal_world,  # noqa: PLC0414 - expose pytest fixture
)

from p2p.platform import demo, ratelimit


def _get(path, headers):
    response = client.get(PATH + path, headers=headers)
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    return response.json()


def _order(db, no, supplier, *, revised=False, next_week=False):
    snapshot = json.dumps(
        {
            "supplier_code": supplier,
            "ship_to_location": "PORTAL-PLANT",
            "lines": [
                {
                    "line_no": 1,
                    "qty": "10.0000",
                    "uom": "EA",
                    "unit_price": "30.00",
                    "description": "Fixture valve",
                    "need_by": "2026-11-12" if next_week else "2026-11-06",
                }
            ],
        }
    )
    version = 2 if revised else 1
    db.execute(
        text("""
        insert into po (no, supplier_code, ship_to_location, status, version)
        values (:no, :supplier, 'PORTAL-PLANT', 'sent', :version)
    """),
        {"no": no, "supplier": supplier, "version": version},
    )
    for issued in range(1, version + 1):
        db.execute(
            text("""
            insert into po_version (po_no, version, made_by, snapshot, sent_at)
            values (:no, :version, 'system:fixture', cast(:snapshot as jsonb), :sent_at)
        """),
            {"no": no, "version": issued, "snapshot": snapshot, "sent_at": START},
        )
    db.execute(
        text("""
        insert into po_line (po_no, line_no, description, qty, uom, unit_price, gst_rate, taxable, source, received_qty)
        values (:no, 1, 'Fixture valve', 10, 'EA', 30, 0, 300, 'contract', 4)
    """),
        {"no": no},
    )


def _register_email(company, supplier, email):
    company.db.execute(
        text("update supplier_contact set email = :email where supplier_code = :supplier"),
        {"email": email, "supplier": supplier},
    )
    company.db.commit()
    response = client.put(
        f"/api/vendors/{supplier}/portal-users",
        headers=company.headers("Buyer", email),
        json={"email": email, "enabled": True, "expected_revision": None, "reason": "Synthetic contact"},
    )
    assert response.status_code == 200, response.text


def test_dashboard_figures_and_work_lists_only_include_the_signed_in_suppliers_records(portal_world):
    make, _, sent = portal_world
    company = make()
    _invite(company, "RFQ-A", "A")
    _invite(company, "RFQ-B", "B")
    company.db.execute(text("insert into location (code, name) values ('PORTAL-PLANT', 'Fixture plant')"))
    _order(company.db, "PO-A-FIRST", "A")
    _order(company.db, "PO-A-REVISED", "A", revised=True, next_week=True)
    _order(company.db, "PO-B-FIRST", "B")
    company.db.execute(
        text("""
        insert into invoice (no, supplier_code, supplier_invoice_no, dedupe_key,
            invoice_date, fy, received_on, taxable, total, status, due_date)
        values ('LOCAL-A', 'A', 'INV-A', 'a', '2026-11-02', '2026-27', '2026-11-03', 125500.25, 125500.25, 'approved', '2026-12-01'),
               ('LOCAL-B', 'B', 'INV-B', 'b', '2026-11-02', '2026-27', '2026-11-03', 99, 99, 'paid', '2026-12-01')
    """)
    )
    company.db.execute(
        text("insert into payment_run (no, run_date, proposed_by) values ('RUN-B', '2026-11-04', 'fixture')")
    )
    company.db.execute(
        text("""
        insert into payment (no, run_no, supplier_code, amount, utr, value_date, status)
        values ('PAY-B', 'RUN-B', 'B', 99, 'BANK-B', '2026-11-04', 'settled')
    """)
    )
    company.db.execute(
        text("insert into payment_allocation (payment_no, invoice_no, amount) values ('PAY-B', 'LOCAL-B', 99)")
    )
    company.db.execute(
        text("""
        insert into supplier_document (supplier_code, doc_type, expires_on, verified)
        values ('A', 'iso', '2026-11-12', true), ('A', 'pan', null, true),
               ('B', 'insurance', '2026-11-16', true)
    """)
    )
    company.db.commit()
    a, b = _login(company, sent), _login(company, sent, "B")
    pending = client.post(
        f"{PATH}/details/bank",
        headers={**b, "Idempotency-Key": "fixture-bank"},
        data={"account_no": "111122223333", "ifsc": "ABCD0123456", "proof_type": "bank_letter"},
        files={"file": PROOF},
    )
    assert pending.status_code == 201, pending.text
    dashboard = _get("/dashboard", a)
    assert dashboard["counts"] == {
        "quotes": 1,
        "confirmations": 1,
        "changes": 1,
        "deliveries": 1,
        "due": 1,
        "paid": 0,
        "documents": 1,
        "bank": 0,
    }
    assert dashboard["amounts"] == {"due": "125500.25", "paid": "0.00"}
    assert dashboard["bank_status"] is None
    assert "RFQ-B" not in str(dashboard) and "PO-B-FIRST" not in str(dashboard)
    assert _get("/dashboard/quotes", a)["items"][0]["no"] == "RFQ-A"
    assert _get("/dashboard/confirmations", a)["items"][0]["no"] == "PO-A-FIRST"
    (change,) = _get("/dashboard/changes", a)["items"]
    assert change["no"] == "PO-A-REVISED" and change["due_at"] is not None
    (delivery,) = _get("/dashboard/deliveries", a)["items"]
    assert delivery["no"] == "PO-A-FIRST" and delivery["lines"][0]["qty"] == "6.0000"
    assert _get("/dashboard/documents", a)["items"][0]["document_type"] == "iso"
    assert _get("/dashboard/due", a)["items"][0]["no"] == "INV-A"
    assert _get("/dashboard/paid", a)["items"] == []
    assert _get("/dashboard/bank", a)["items"] == []
    assert _get("/dashboard", b)["bank_status"] == "pending"
    assert _get("/dashboard", b)["amounts"] == {"due": "0.00", "paid": "99.00"}
    assert _get("/dashboard/paid", b)["items"][0]["no"] == "INV-B"
    assert "111122223333" not in str(_get("/dashboard/bank", b))
    assert client.get(PATH + "/dashboard", headers=company.headers("Buyer", "fixture")).status_code == 401
    assert client.get(PATH + "/dashboard/is_not_a_list", headers=a).status_code == 404


def test_dashboard_uses_the_sessions_tenant_even_with_overlapping_supplier_and_rfq_numbers(portal_world):
    make, _, sent = portal_world
    one, two = make(), make("birch")
    _invite(one, "RFQ-SHARED", "A")
    _invite(two, "RFQ-SHARED", "B")
    _invite(two, "RFQ-SECOND", "A")
    _invite(two, "RFQ-THIRD", "A")
    a, b = _login(one, sent), _login(two, sent)
    assert _get("/dashboard", a)["counts"]["quotes"] == 1
    assert _get("/dashboard", b)["counts"]["quotes"] == 2
    page = _get("/dashboard/quotes?limit=1", b)
    assert page["items"][0]["no"] == "RFQ-SECOND"
    assert _get(f"/dashboard/quotes?after_id={page['next_after_id']}", b)["items"][0]["no"] == "RFQ-THIRD"
    assert [item["no"] for item in _get(f"/dashboard/quotes?company={two.slug}&supplier_code=B", a)["items"]] == [
        "RFQ-SHARED"
    ]


def test_rfq_stays_on_dashboard_until_this_supplier_submits_a_quote(portal_world):
    make, _, sent = portal_world
    company = make()
    _invite(company, "RFQ-SHARED", "A")
    company.db.execute(
        text("insert into rfq_supplier (rfq_no, supplier_code, invited_at) values ('RFQ-SHARED', 'B', :now)"),
        {"now": START},
    )
    company.db.commit()
    a, b = _login(company, sent), _login(company, sent, "B")
    draft = client.post(
        PATH + "/rfqs/RFQ-SHARED/quotes",
        headers={**b, "Idempotency-Key": "draft"},
        json={
            "rfq_revision": 1,
            "lines": [
                {
                    "line_no": 1,
                    "qty": "10",
                    "unit_price": "118.00",
                    "currency": "INR",
                    "gst_rate": "18",
                    "price_includes_gst": True,
                    "delivery_on": "2026-11-15",
                }
            ],
            **QUOTE_TERMS,
        },
    )
    assert draft.status_code == 201, draft.text
    assert _get("/dashboard", b)["counts"]["quotes"] == 1
    submitted = client.post(
        f"{PATH}/quotes/{draft.json()['id']}/submit",
        headers={**b, "Idempotency-Key": "submit"},
        json={"revision": 1},
    )
    assert submitted.status_code == 200, submitted.text
    assert _get("/dashboard/quotes", b)["items"] == []
    assert _get("/dashboard/quotes", a)["items"][0]["no"] == "RFQ-SHARED"


def test_portal_sign_in_resolves_a_unique_email_or_disambiguates_with_a_company_link(portal_world):
    make, _, sent = portal_world
    one, two = make(), make("birch")
    email = f"billing-{uuid4().hex}@fixture.example"
    _register_email(one, "A", email)
    _invite(one, "RFQ-ONE", "A")
    _invite(two, "RFQ-TWO", "A")
    ratelimit.reset()

    def code(fields):
        response = client.post(PATH + "/auth/code", json=fields)
        assert response.status_code == 202 and response.json() == {"status": "accepted"}

    def verify(fields):
        result = client.post(PATH + "/auth/verify", json={**fields, "code": sent[-1]})
        assert result.status_code == 200, result.text
        return {"Authorization": "Bearer " + result.json()["token"]}

    code({"email": email.upper()})
    assert _get("/dashboard/quotes", verify({"email": email}))["items"][0]["no"] == "RFQ-ONE"
    before = len(sent)
    _register_email(two, "A", email)
    code({"email": email})
    code({"email": "unknown@fixture.example"})
    assert len(sent) == before
    scoped = {"email": email, "company": two.slug}
    code(scoped)
    assert _get("/dashboard/quotes", verify(scoped))["items"][0]["no"] == "RFQ-TWO"


def test_demo_enrolment_uses_one_primary_contact_for_each_active_supplier(portal_world):
    make, _, sent = portal_world
    company = make()
    company.db.execute(text("update supplier set status = 'blocked' where code = 'B'"))
    company.db.execute(
        text("""
        insert into supplier_contact (supplier_code, email, is_primary)
        values ('A', 'secondary@fixture.example', false)
    """)
    )
    company.db.commit()
    demo.register_supplier_contacts(company.db, company.buyer)
    members = company.db.execute(text("select supplier_code, canonical_email from supplier_portal_user")).all()
    assert members == [("A", "shop@supplier.example")]
    fields = {"company": company.slug, "email": members[0].canonical_email}
    assert client.post(PATH + "/auth/code", json=fields).status_code == 202
    assert client.post(PATH + "/auth/verify", json={**fields, "code": sent[-1]}).status_code == 200
