"""Supplier-facing fields and ownership at the portal API boundary."""

import json
from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import text
from test_supplier_portal import PATH, QUOTE_TERMS, START, _invite, _issue, _login, _verify, client
from test_supplier_portal import portal_world as portal_world

from p2p.orders import document, quotes, versions
from p2p.suppliers import portal_quotes

OFFER = {
    "line_no": 1,
    "qty": "10",
    "unit_price": "118.00",
    "currency": "INR",
    "gst_rate": "18",
    "price_includes_gst": True,
    "delivery_on": "2026-11-15",
}


def _get(path: str, headers: dict[str, str]) -> dict[str, Any]:
    response = client.get(PATH + path, headers=headers)
    assert response.status_code == 200, response.text
    result: dict[str, Any] = response.json()
    return result


def _quote(
    path: str,
    headers: dict[str, str],
    key: str,
    body: dict[str, Any],
    *,
    method: str = "POST",
    status: int = 200,
) -> dict[str, Any]:
    response = client.request(method, PATH + path, headers={**headers, "Idempotency-Key": key}, json=body)
    assert response.status_code == status, response.text
    result: dict[str, Any] = response.json()
    return result


def test_invited_supplier_sees_rfq_need_by_delivery_place_and_terms(portal_world):
    # Given a sent invitation with a named location and commercial terms.
    make, _, sent = portal_world
    co = make()
    _invite(co, "RFQ-TERMS", "A")
    co.db.execute(
        text(
            "insert into location (code, name, address, city, pincode) "
            "values ('TEST-PLANT', 'Test plant', '1 Sample Road', 'Pune', '410501')"
        )
    )
    co.db.execute(
        text("insert into org_user (code, name, email) values ('BUY-RFQ', 'Sample buyer', 'buyer@factory.example')")
    )
    co.db.execute(
        text(
            "update rfq set delivery_location = 'TEST-PLANT', payment_terms_proposed = '30 days after delivery', "
            "delivery_terms = 'Deliver to Gate 2', buyer = 'BUY-RFQ' where no = 'RFQ-TERMS'"
        )
    )
    co.db.execute(text("update rfq_line set need_by = '2026-11-15' where rfq_no = 'RFQ-TERMS'"))
    co.db.commit()
    a, b = _login(co, sent), _login(co, sent, "B")

    # When both suppliers open that RFQ, only the invited one gets the details.
    detail = _get("/rfqs/RFQ-TERMS", a)
    assert detail["lines"][0]["need_by"] == "2026-11-15"
    assert detail["delivery_place"] == {"name": "Test plant", "address": "1 Sample Road, Pune, 410501"}
    assert detail["buyer_contact"] == {"name": "Sample buyer", "email": "buyer@factory.example"}
    assert detail["terms"] == {
        "payment": "30 days after delivery",
        "delivery": "Deliver to Gate 2",
        "quote_by": "2026-11-06",
    }
    assert detail["quote"] is None
    assert client.get(f"{PATH}/rfqs/RFQ-TERMS", headers=b).status_code == 404


def test_typed_quote_keeps_its_attachment_and_only_prices_invited_lines(
    portal_world: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given two invited suppliers, one with a line-specific invitation and the other invited to quote all lines.
    make, clock, sent = portal_world
    co = make()
    _invite(co, "RFQ-ATTACH", "A")  # type: ignore[no-untyped-call]
    co.db.execute(text("update rfq_supplier set line_nos = array[1] where rfq_no = 'RFQ-ATTACH'"))
    co.db.execute(
        text("insert into rfq_supplier (rfq_no, supplier_code, invited_at) values ('RFQ-ATTACH', 'B', :sent)"),
        {"sent": START},
    )
    co.db.execute(
        text(
            "insert into rfq_line (rfq_no, line_no, request_no, request_line_no, description, qty, uom) "
            "values ('RFQ-ATTACH', 2, 'REQ-SYNTH', 2, 'Second item', 5, 'EA')"
        )
    )
    co.db.commit()
    a, b = _login(co, sent), _login(co, sent, "B")  # type: ignore[no-untyped-call]
    path = "/rfqs/RFQ-ATTACH"
    detail = _get(path, a)
    assert [line["line_no"] for line in detail["lines"]] == [1]
    assert [line["line_no"] for line in _get(path, b)["lines"]] == [1, 2]
    assert detail["can_revise_quote"] and detail["quote_upload_limit_bytes"] > 0
    uninvited = client.post(
        PATH + path + "/quote-preview",
        headers=a,
        json={"rfq_revision": 1, "lines": [{**OFFER, "line_no": 2}]},
    )
    assert uninvited.status_code == 422

    # When the supplier attaches a file to typed prices, extraction has no say over those values.
    def do_not_extract(*args: object, **kwargs: object) -> None:
        pytest.fail("A typed quote does not read prices from its attachment")

    monkeypatch.setattr(portal_quotes, "extract", do_not_extract)
    offer = {"rfq_revision": 1, "lines": [OFFER], **QUOTE_TERMS}
    saved = client.post(
        PATH + path + "/quotes",
        headers={**a, "Idempotency-Key": "attach-quote"},
        data={"offer": json.dumps(offer)},
        files={"file": ("quote.pdf", b"%PDF-1.4\nsynthetic quotation\n%%EOF", "application/pdf")},
    )
    assert saved.status_code == 201, saved.text
    draft = saved.json()
    assert draft["has_attachment"] and not draft["evidence"]

    # Then the canonical quote uses the typed price, and revision availability follows the business cutoff.
    submitted = _quote(f"/quotes/{draft['id']}/submit", a, "sent-quote", {"revision": draft["revision"]})
    assert submitted["lines"][0]["unit_price_ex_gst"] == "100.00"
    receipt = _get(path, a)["quote"]
    assert receipt["has_attachment"] and receipt["submitted_at"]
    assert _get(path, a)["can_revise_quote"]
    clock[0] += timedelta(days=1)
    # a day later the 8-hour supplier session has ended: sign in again
    assert _issue(co, "A").status_code == 202
    a = {"Authorization": "Bearer " + _verify(co, sent[-1], "A").json()["token"]}
    assert not _get(path, a)["can_revise_quote"]


def test_portal_quote_terms_survive_edit_and_reach_the_buyers_comparison(portal_world):
    # Given a supplier drafts an offer, including the commercial terms.
    make, clock, sent = portal_world
    co = make()
    _invite(co, "RFQ-QUOTE", "A")
    a = _login(co, sent)
    path = "/rfqs/RFQ-QUOTE"
    initial = {**QUOTE_TERMS, "freight_included": False, "freight": "125.75", "remarks": "  Includes packing.  "}
    first = _quote(path + "/quotes", a, "draft", {"rfq_revision": 1, "lines": [OFFER], **initial}, status=201)
    assert first["valid_until"] == "2026-12-10" and first["remarks"] == "Includes packing."
    assert _get(path, a)["quote"] == first

    # When the supplier edits the draft and signs in again without knowing its ID.
    draft_path = f"/quotes/{first['id']}"
    terms = {"valid_until": "2026-12-20", "remarks": "Packed in reusable crates.", "warranty_months": 12}
    updated = _quote(draft_path, a, "edit", {"revision": 1, "lines": [OFFER], **terms}, method="PUT")
    assert updated == _get(draft_path, a)
    assert updated["revision"] == 2
    terms = {**initial, **terms}
    clock[0] += timedelta(seconds=31)
    another_session = _login(co, sent)
    assert _get(path, another_session)["quote"] == updated
    result = _quote(draft_path + "/submit", another_session, "submit", {"revision": 2})

    # Then the latest draft revision links to the canonical submitted offer and its terms.
    for key, value in terms.items():
        assert result[key] == value
    assert result["lines"][0]["unit_price_ex_gst"] == "100.00"
    submitted = _get(path, a)["quote"]
    assert submitted["status"] == "submitted" and submitted["quote_id"] == result["quote_id"]
    assert {key: submitted[key] for key in terms} == terms
    saved = co.db.execute(text("select valid_until, remarks from quote where no = :q"), {"q": result["quote_id"]}).one()
    assert (saved.valid_until.isoformat(), saved.remarks) == (terms["valid_until"], terms["remarks"])
    comparison = quotes.comparison_as_shown(co.db, "RFQ-QUOTE", START.date(), explain=True)
    (line,) = comparison.lines
    (offer,) = line.offers
    assert offer.quote_no == result["quote_id"]
    assert (offer.payment_days, offer.charges) == (30, Decimal("125.75"))
    assert offer.delivery_date.isoformat() == OFFER["delivery_on"]
    displayed_terms = line.explanation["trial"]["offers"][offer.quote_no]
    assert displayed_terms["payment_terms_code"] == "NET30"
    assert displayed_terms["warranty_months"] == terms["warranty_months"]
    assert (
        co.db.execute(
            text(
                "select count(*) from audit_event where action = 'supplier_portal.quote_draft' and entity_id = :draft"
            ),
            {"draft": str(first["id"])},
        ).scalar_one()
        == 3
    )


def test_optional_portal_terms_reach_the_quote_and_the_buyers_comparison(portal_world):
    # Given a supplier adds packing, insurance, a tooling charge and a price linked to copper
    make, _, sent = portal_world
    co = make()
    _invite(co, "RFQ-EXTRA", "A")
    a = _login(co, sent)
    extra = {
        "packing_forwarding": "40", "insurance": "25.50", "one_off_charge": "600", "one_off_label": "Tooling",
        "price_basis": "linked", "price_metal": "copper", "price_base_rate": "780", "price_base_uom": "kg",
    }  # fmt: skip
    terms = {**QUOTE_TERMS, "freight_included": False, "freight": "100", **extra}

    # When it submits
    first = _quote("/rfqs/RFQ-EXTRA/quotes", a, "draft", {"rfq_revision": 1, "lines": [OFFER], **terms}, status=201)
    result = _quote(f"/quotes/{first['id']}/submit", a, "submit", {"revision": 1})

    # Then the quote keeps them and the comparison counts the charges in the delivered cost
    row = co.db.execute(
        text(
            "select packing_forwarding, insurance, one_off_charge, one_off_label, price_basis, price_metal, "
            "price_base_rate, price_base_uom, freight_included from quote where no = :q"
        ),
        {"q": result["quote_id"]},
    ).one()
    assert tuple(row) == (
        Decimal("40"), Decimal("25.50"), Decimal("600"), "Tooling", "linked", "copper", Decimal("780"), "kg", False,
    )  # fmt: skip
    comparison = quotes.comparison_as_shown(co.db, "RFQ-EXTRA", START.date(), explain=True)
    (offer,) = comparison.lines[0].offers
    assert offer.charges == Decimal("765.50")  # freight 100 + packing 40 + insurance 25.50 + tooling 600
    assert comparison.suppliers[0]["price_basis"] == "linked"


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"price_basis": "linked"}, "Name the metal the price is linked to."),
        ({"price_metal": "copper"}, "Choose a price linked to a metal before giving the metal and its base rate."),
        ({"insurance": "-1"}, "Insurance must be zero or more."),
        ({"one_off_charge": "abc"}, "One-off charge"),
    ],
)
def test_a_bad_optional_term_is_refused_with_words(portal_world, change, message):
    make, _, sent = portal_world
    co = make()
    _invite(co, "RFQ-BADX", "A")
    headers = _login(co, sent)

    refused = _quote(
        "/rfqs/RFQ-BADX/quotes", headers, "draft",
        {"rfq_revision": 1, "lines": [OFFER], **QUOTE_TERMS, **change}, status=422,
    )  # fmt: skip

    assert message in str(refused["detail"])


@pytest.mark.parametrize(
    "omission, message",
    [
        ("payment_days", "Enter payment terms in days."),
        ("freight_included", "Choose whether freight is included or charged separately."),
        ("freight", "Enter the freight amount when it is charged separately."),
        ("warranty_months", "Enter warranty in months."),
        ("valid_until", "Enter a valid-until date."),
        ("delivery_on", "Enter a delivery date for line 1."),
    ],
)
def test_draft_can_be_saved_but_a_required_term_must_be_set_before_submission(portal_world, omission, message):
    # Given an offered line and the standard RFQ terms, with one answer left blank.
    make, _, sent = portal_world
    co = make()
    _invite(co, "RFQ-REQUIRED", "A")
    headers = _login(co, sent)
    terms = {key: value for key, value in QUOTE_TERMS.items() if key != omission}
    if omission == "freight":
        terms["freight_included"] = False
    line = {key: value for key, value in OFFER.items() if key != omission}
    draft = _quote(
        "/rfqs/RFQ-REQUIRED/quotes", headers, "draft", {"rfq_revision": 1, "lines": [line], **terms}, status=201
    )
    assert omission in {issue["field"] for issue in draft["issues"]}

    # When submitted, the portal explains what to enter and leaves the draft open for editing.
    refused = _quote(f"/quotes/{draft['id']}/submit", headers, "submit", {"revision": 1}, status=422)
    assert refused["detail"] == message
    assert _get(f"/quotes/{draft['id']}", headers)["status"] == "needs_review"
    assert co.db.execute(text("select count(*) from quote where rfq_no = 'RFQ-REQUIRED'")).scalar_one() == 0


def test_shared_rfq_never_exposes_another_suppliers_quote(portal_world):
    # Given both suppliers are invited to the same RFQ and only B has an offer.
    make, _, sent = portal_world
    co = make()
    _invite(co, "RFQ-SHARED", "A")
    co.db.execute(
        text("insert into rfq_supplier (rfq_no, supplier_code, invited_at) values ('RFQ-SHARED', 'B', :now)"),
        {"now": START},
    )
    co.db.commit()
    a, b = _login(co, sent), _login(co, sent, "B")
    rfq_path = "/rfqs/RFQ-SHARED"
    draft = _quote(
        rfq_path + "/quotes",
        b,
        "draft-b",
        {"rfq_revision": 1, "lines": [OFFER], **QUOTE_TERMS, "remarks": "B-only"},
        status=201,
    )
    _quote(f"/quotes/{draft['id']}/submit", b, "submit-b", {"revision": 1})

    # Then A's lookup is empty and even the guessed draft ID returns 404.
    assert _get(rfq_path, b)["quote"]["remarks"] == "B-only"
    assert _get(rfq_path, a)["quote"] is None
    assert client.get(f"{PATH}/quotes/{draft['id']}", headers=a).status_code == 404


def test_supplier_pdf_returns_the_exact_issued_version_and_hides_foreign_and_draft_versions(portal_world, monkeypatch):
    # Given distinct PDFs for two issued versions, a draft version and another supplier's order.
    make, _, sent = portal_world
    co = make()
    co.db.execute(text("insert into location (code, name) values ('LOC', 'Test plant')"))
    blobs = {}
    for order, supplier, version, sent_version in (
        ("PO-A", "A", 1, True),
        ("PO-A", "A", 2, True),
        ("PO-A", "A", 3, False),
        ("PO-B", "B", 1, True),
    ):
        co.db.execute(
            text(
                "insert into po (no, supplier_code, ship_to_location, status, version) "
                "values (:no, :s, 'LOC', 'sent', :v) on conflict (no) do update set version = excluded.version"
            ),
            {"no": order, "s": supplier, "v": version},
        )
        pdf = f"%PDF-1.4\nSynthetic {order} version {version}\n%%EOF\n".encode()
        blobs[order, version] = pdf
        monkeypatch.setattr(document, "order_document", lambda *args, blob=pdf: blob)
        assert versions.issue_document(co.db, co.slug, order) is not None
        if sent_version:
            versions.mark_sent(co.db, order, version, "orders@supplier.example")
    co.db.commit()
    monkeypatch.setattr(document, "order_document", lambda *args: pytest.fail("PDF must not be regenerated"))
    a, b = _login(co, sent), _login(co, sent, "B")

    # When A opens the order and follows the signed-in PDF link.
    order = _get("/orders/PO-A", a)
    assert order["version"] == 2 and order["pdf_url"] == f"{PATH}/orders/PO-A/versions/2/pdf"
    current = client.get(order["pdf_url"], headers=a)
    assert current.status_code == 200 and current.content == blobs["PO-A", 2]
    assert current.headers["content-type"] == "application/pdf"
    assert current.headers["cache-control"] == "no-store"
    assert client.get(f"{PATH}/orders/PO-A/versions/1/pdf", headers=a).content == blobs["PO-A", 1]

    # Then unsigned, unsent and foreign requests omit the file entirely.
    foreign = _get("/orders/PO-B", b)["pdf_url"]
    assert client.get(foreign, headers=b).content == blobs["PO-B", 1]
    assert client.get(foreign, headers=a).status_code == 404
    assert client.get(f"{PATH}/orders/PO-A/versions/3/pdf", headers=a).status_code == 404
    assert client.get(order["pdf_url"]).status_code == 401


def _invoice_pair(db):
    db.execute(
        text("""
        insert into invoice (no, supplier_code, supplier_invoice_no, dedupe_key, invoice_date, fy,
                             received_on, taxable, total, tds_amount, due_date, status)
        values ('INV-A', 'A', 'SHARED', 'a', '2026-10-31', '2026-27',
                '2026-11-01', 100, 118, 10, '2026-11-30', 'part_paid'),
               ('INV-B', 'B', 'SHARED', 'b', '2026-10-30', '2026-27',
                '2026-11-01', 300, 354, 30, '2026-11-28', 'paid')
    """)
    )


def test_held_invoices_show_the_signed_in_supplier_what_to_do(portal_world):
    # Given held invoices for two suppliers and an internal match note.
    make, _, sent = portal_world
    co = make()
    _invoice_pair(co.db)
    co.db.execute(
        text("""
        update invoice set status = 'blocked', payment_block = 'match', block_reason = 'Internal review notes',
            supplier_invoice_no = no || '-SUPPLIER'
        where no in ('INV-A', 'INV-B')
    """)
    )
    co.db.execute(
        text("""
        insert into match_result (invoice_no, result, reasons)
        values ('INV-A', 'blocked', array['qty_over_received']), ('INV-B', 'blocked', array['service_not_confirmed'])
    """)
    )
    co.db.commit()
    a, b = _login(co, sent), _login(co, sent, "B")

    # When each opens Payments, the list and count only include their own holds.
    for headers, number, day, amount, reason, step in (
        (
            a,
            "INV-A-SUPPLIER",
            "2026-10-31",
            "118.00",
            "The invoice quantity is higher than the quantity confirmed as received.",
            "Check the quantity and share your delivery proof with the buyer.",
        ),
        (
            b,
            "INV-B-SUPPLIER",
            "2026-10-30",
            "354.00",
            "The billed service is awaiting confirmation.",
            "Share your completion proof with the buyer.",
        ),
    ):
        (invoice,) = _get("/payments?limit=1", headers)["items"]
        assert (invoice["invoice_no"], invoice["invoice_date"], invoice["gross_amount"]) == (number, day, amount)
        assert invoice["status"] == "on_hold"
        assert invoice["holds"] == [{"reason": reason, "next_step": step}]
        assert "Internal review notes" not in str(invoice)
        assert _get("/payments/summary", headers)["on_hold"] == 1


def test_local_invoice_and_payment_amounts_dates_and_references_stay_supplier_scoped(portal_world):
    # Given equal supplier invoice numbers and separate payment allocations and bank references.
    make, _, sent = portal_world
    co = make()
    _invoice_pair(co.db)
    co.db.execute(
        text("insert into payment_run (no, run_date, proposed_by) values ('RUN-TEST', '2026-11-01', 'fixture')")
    )
    co.db.execute(
        text("""
        insert into payment (no, run_no, supplier_code, amount, tds_amount, utr, value_date, status)
        values ('PAY-A1', 'RUN-TEST', 'A', 50.25, 10, 'UTR-A1', '2026-11-03', 'settled'),
               ('PAY-A2', 'RUN-TEST', 'A', 30.25,  0, 'UTR-A2', '2026-11-05', 'settled'),
               ('PAY-B1', 'RUN-TEST', 'B', 324,  30, 'UTR-B1', '2026-11-04', 'settled'),
               ('PAY-A3', 'RUN-TEST', 'A',  20,   0, 'UTR-PENDING', '2026-11-06', 'recorded')
    """)
    )
    co.db.execute(
        text("""
        insert into payment_allocation (payment_no, invoice_no, amount)
        values ('PAY-A1', 'INV-A', 50.25), ('PAY-A2', 'INV-A', 30.25), ('PAY-B1', 'INV-B', 324),
               ('PAY-B1', 'INV-A', 1), ('PAY-A3', 'INV-A', 20)
    """)
    )
    co.db.commit()
    a, b = _login(co, sent), _login(co, sent, "B")

    # Then A sees only its confirmed payments and amounts to the paisa, even with a foreign allocation.
    (invoice,) = _get("/payments", a)["items"]
    assert {
        key: invoice[key]
        for key in (
            "invoice_no",
            "invoice_date",
            "gross_amount",
            "tds_deducted",
            "net_paid",
            "due_date",
            "paid_date",
        )
    } == {
        "invoice_no": "SHARED",
        "invoice_date": "2026-10-31",
        "gross_amount": "118.00",
        "tds_deducted": "10.00",
        "net_paid": "80.50",
        "due_date": "2026-11-30",
        "paid_date": "2026-11-05",
    }
    assert [(p["net_paid"], p["paid_date"], p["bank_reference"]) for p in invoice["payments"]] == [
        ("50.25", "2026-11-03", "UTR-A1"),
        ("30.25", "2026-11-05", "UTR-A2"),
    ]
    assert invoice["payments"][0]["transfer_tds"] == "10.00"
    (foreign,) = _get("/payments", b)["items"]
    assert foreign["gross_amount"] == "354.00"
    assert [p["bank_reference"] for p in foreign["payments"]] == ["UTR-B1"]


def test_erp_owned_payment_details_use_only_the_suppliers_active_observations(portal_world):
    # Given ERP status ownership and active, reversed and foreign payment facts.
    make, _, sent = portal_world
    co = make()
    _invoice_pair(co.db)
    co.db.execute(text("insert into field_owner (entity, field, owner) values ('payment_status', 'status', 'erp')"))
    co.db.execute(
        text("""
        insert into erp_document_observation (external_system, entity, external_key, payload, version_hash, active)
        select 'erp:test', 'payment_status', ref,
            jsonb_build_object('invoice_no', 'SHARED', 'supplier_code', supplier, 'payment_ref', ref,
                               'status', status, 'amount', amount, 'paid_on', day, 'as_of', day, 'currency', 'INR'),
            ref, active
        from (values ('ERP-A-VALID', 'A', 'part_paid', '49.50', '2026-11-05', true),
                     ('ERP-A-REVERSED', 'A', 'reversed', '20.00', '2026-11-04', false),
                     ('ERP-B-PRIVATE', 'B', 'paid', '324.00', '2026-11-06', true))
        as observed(ref, supplier, status, amount, day, active)
    """)
    )
    co.db.commit()

    # Then the confirmed ERP transfer supplies the reported amount, date and reference.
    (invoice,) = _get("/payments", _login(co, sent))["items"]
    assert invoice["status"] == "part_paid" and invoice["net_paid"] == "49.50"
    assert invoice["paid_date"] == "2026-11-05"
    assert [p["bank_reference"] for p in invoice["payments"]] == ["ERP-A-VALID"]


def test_combined_transfer_with_unallocated_interest_keeps_invoice_net_unknown(portal_world):
    # Given two invoices settled together and the bank transfer includes interest not split by invoice.
    make, _, sent = portal_world
    co = make()
    _invoice_pair(co.db)
    co.db.execute(
        text("""
        insert into invoice (no, supplier_code, supplier_invoice_no, dedupe_key, invoice_date, fy,
                             received_on, taxable, total, status)
        values ('INV-C', 'A', 'SECOND', 'c', '2026-10-31', '2026-27', '2026-11-01', 100, 100, 'paid')
    """)
    )
    co.db.execute(
        text("insert into payment_run (no, run_date, proposed_by) values ('RUN-TEST', '2026-11-01', 'fixture')")
    )
    co.db.execute(
        text("""
        insert into payment (no, run_no, supplier_code, amount, tds_amount, msme_interest, utr, value_date, status)
        values ('PAY-1', 'RUN-TEST', 'A', 210, 10, 2, 'SHARED-UTR', '2026-11-05', 'settled')
    """)
    )
    co.db.execute(
        text("""
        insert into payment_allocation (payment_no, invoice_no, amount)
        values ('PAY-1', 'INV-A', 108), ('PAY-1', 'INV-C', 100)
    """)
    )
    co.db.commit()

    # Then each invoice shows the confirmed transfer without claiming the full amount was paid on that invoice.
    invoices = _get("/payments", _login(co, sent))["items"]
    assert [invoice["invoice_no"] for invoice in invoices] == ["SHARED", "SECOND"]
    for invoice in invoices:
        assert invoice["net_paid"] is None
        (transfer,) = invoice["payments"]
        assert (transfer["bank_reference"], transfer["transfer_amount"], transfer["net_paid"]) == (
            "SHARED-UTR",
            "210.00",
            None,
        )


def test_supplier_profile_only_lists_own_contacts_with_masked_email(portal_world):
    # Given distinct contact records for A and B and the portal memberships they use to sign in.
    make, _, sent = portal_world
    co = make()
    co.db.execute(text("update company set short_name = 'Sample buying company'"))
    co.db.execute(
        text(
            "insert into company (code, legal_name, short_name) "
            "select 'TEST', 'Sample buying company Ltd', 'Sample buying company' "
            "where not exists (select 1 from company)"
        )
    )
    co.db.execute(text("update supplier_contact set name = 'Signed-in contact' where supplier_code = 'A'"))
    co.db.execute(
        text("""
        insert into supplier_contact (supplier_code, name, role, email, phone, is_primary)
        values ('A', 'Account desk', 'Accounts', 'accounts@sample.example', '555-0101', false),
               ('B', 'Foreign desk', 'Dispatch', 'foreign@sample.example', '555-0102', false)
    """)
    )
    co.db.commit()
    a, b = _login(co, sent), _login(co, sent, "B")

    # Then only A's contacts are returned to A, with the canonical email mask.
    profile = _get("/details", a)
    assert profile["company_name"] == "Sample buying company"
    assert profile["contact_name"] == "Signed-in contact"
    assert profile["contacts"][-1] == {
        "name": "Account desk",
        "role": "Accounts",
        "email": "a****@sample.example",
        "phone": "555-0101",
    }
    assert "accounts@sample.example" not in str(profile)
    assert "Foreign desk" not in str(profile) and "555-0102" not in str(profile)
    other = _get("/details", b)
    assert other["contact_name"] is None
    assert other["contacts"][-1]["email"] == "f****@sample.example"
