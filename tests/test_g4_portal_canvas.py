"""Supplier portal canvas reads and the Finance verification flow."""

import re
from collections.abc import Callable
from datetime import datetime, timedelta
from decimal import Decimal
from typing import cast

import pytest
from sqlalchemy import text
from test_supplier_portal import CONTACT, PATH, PROOF, START, Company, client
from test_supplier_portal import _invite as invite_supplier
from test_supplier_portal import _login as login_supplier
from test_supplier_portal import portal_world as portal_world

from p2p.platform import mail, outbox

PortalWorld = tuple[Callable[..., Company], list[datetime], list[str]]
_invite = cast(Callable[[Company, str, str], None], invite_supplier)
_login = cast(Callable[..., dict[str, str]], login_supplier)


def test_supplier_profile_shows_its_own_registered_company_fields(portal_world: PortalWorld) -> None:
    # Given distinct company records sharing the same supplier contact email.
    make, _, sent = portal_world
    company = make()
    company.db.execute(text("update supplier set pan = 'ABCPA0000A', msme_category = 'small' where code = 'A'"))
    company.db.execute(
        text(
            "insert into supplier_address (supplier_code, type, address, city) "
            "values ('A', 'registered', '1 Sample Road', 'Pune'), ('B', 'registered', '2 Fixture Road', 'Pune')"
        )
    )
    company.db.commit()
    supplier = _login(company, sent)

    # When the signed-in supplier opens its company profile.
    profile = client.get(f"{PATH}/details", headers=supplier).json()

    # Then its PAN and address are shown and the other company's fields are absent.
    assert profile["company"]["pan"] == "ABCPA0000A"
    assert profile["company"]["address"] == "1 Sample Road, Pune"
    assert profile["company"]["msme_category"] == "small"
    assert "2 Fixture Road" not in str(profile)


def test_uninvited_supplier_cannot_download_the_rfq_pdf_or_excel_form(portal_world: PortalWorld) -> None:
    # Given an invitation addressed to only one of the two suppliers.
    make, _, sent = portal_world
    company = make()
    _invite(company, "RFQ-SHEET", "A")
    invited, other = _login(company, sent), _login(company, sent, "B")

    # When the invitee downloads the issued documents.
    sheet = client.get(f"{PATH}/rfqs/RFQ-SHEET/quote-form", headers=invited)
    pdf = client.get(f"{PATH}/rfqs/RFQ-SHEET/pdf", headers=invited)

    # Then the content has its expected format and access stays with the invitation.
    assert sheet.status_code == pdf.status_code == 200
    assert sheet.content.startswith(b"PK") and pdf.content.startswith(b"%PDF")
    for suffix in ("quote-form", "pdf"):
        assert client.get(f"{PATH}/rfqs/RFQ-SHEET/{suffix}", headers=other).status_code == 404


def test_quote_preview_prices_complete_lines_without_creating_a_draft(portal_world: PortalWorld) -> None:
    # Given an invited supplier has priced one line inclusive of GST.
    make, _, sent = portal_world
    company = make()
    _invite(company, "RFQ-PREVIEW", "A")
    invited, other = _login(company, sent), _login(company, sent, "B")
    path = f"{PATH}/rfqs/RFQ-PREVIEW/quote-preview"
    offer = {
        "rfq_revision": 1,
        "lines": [
            {
                "line_no": 1,
                "qty": "10",
                "unit_price": "118.00",
                "currency": "INR",
                "gst_rate": "18",
                "price_includes_gst": True,
            }
        ],
    }

    # When the editor asks for a preview.
    result = client.post(path, headers=invited, json=offer)

    # Then the totals are exact and the quote table is untouched.
    assert result.status_code == 200, result.text
    assert result.json() == {
        "lines": [{"line_no": 1, "amount": "1000.00"}],
        "taxable": "1000.00",
        "gst": "180.00",
        "total": "1180.00",
        "subtotal_with_freight": "1000.00",
        "total_with_freight": "1180.00",
    }
    with_freight = client.post(path, headers=invited, json={**offer, "freight_included": False, "freight": "125.75"})
    assert with_freight.status_code == 200, with_freight.text
    assert with_freight.json()["subtotal_with_freight"] == "1125.75"
    assert with_freight.json()["gst"] == "202.64"
    assert with_freight.json()["total_with_freight"] == "1328.39"
    assert client.post(path, headers=other, json=offer).status_code == 404
    assert company.db.execute(text("select count(*) from supplier_portal_quote_draft")).scalar_one() == 0


def test_supplier_order_amounts_come_from_the_issued_snapshot(portal_world: PortalWorld) -> None:
    # Given a purchase order with one issued version and a different unsent revision.
    make, _, sent = portal_world
    company = make()
    company.db.execute(text("insert into location (code, name) values ('LOC', 'Synthetic receiving place')"))
    company.db.execute(
        text(
            "insert into po (no, supplier_code, ship_to_location, status, version) "
            "values ('PO-CANVAS', 'A', 'LOC', 'sent', 2)"
        )
    )
    for version, amount, sent_at in [(1, "118.00", START), (2, "236.00", None)]:
        company.db.execute(
            text("""
                insert into po_version (po_no, version, made_by, snapshot, sent_at)
                values ('PO-CANVAS', :v, 'system:fixture', jsonb_build_object('supplier_code', 'A',
                    'total', cast(:total as text), 'taxable', '100.00', 'igst', '18.00',
                    'delivery_terms', 'for_destination', 'lines', jsonb_build_array(jsonb_build_object(
                        'line_no', 1, 'item_code', 'FIXTURE', 'description', 'Fixture valve', 'qty', '1', 'unit_price', '100',
                        'uom', 'EA', 'taxable', '100.00', 'igst', '18.00', 'gst_rate', '18'))), :sent_at)
            """),
            {"v": version, "total": amount, "sent_at": sent_at},
        )
    company.db.commit()
    invited, other = _login(company, sent), _login(company, sent, "B")

    # When the supplier lists its orders and opens this one.
    (listed,) = client.get(f"{PATH}/orders", headers=invited).json()["items"]
    result = client.get(f"{PATH}/orders/PO-CANVAS", headers=invited)

    # Then the list and detail use the same issued facts.
    assert result.status_code == 200, result.text
    assert listed["total"] == result.json()["total"] == "118.00"
    assert result.json()["lines"][0]["item_name"] == "Fixture valve"
    assert result.json()["lines"][0]["amount"] == "118.00"
    assert result.json()["lines"][0]["gst_rate"] == "18"
    assert result.json()["taxable"] == "100.00" and result.json()["gst"] == "18.00"
    assert result.json()["lines"][0]["taxable"] == "100.00"
    assert result.json()["delivery_terms"] == "Delivered to our location"
    assert result.json()["ack_due_on"]
    assert result.json()["lines"][0]["slip_days"] == 3
    assert Decimal(result.json()["lines"][0]["price_rise_pct"]) == Decimal("2")
    assert client.get(f"{PATH}/orders/PO-CANVAS", headers=other).status_code == 404


def test_supplier_payments_keep_foreign_amounts_out_of_next_payment_and_holds(portal_world: PortalWorld) -> None:
    # Given one approved payment run with a separate amount for each supplier.
    make, _, sent = portal_world
    company = make()
    company.db.execute(
        text("""
        insert into payment_run (no, proposed_by, run_date, status)
        values ('RUN-CANVAS', 'fixture', '2026-11-10', 'approved')
    """)
    )
    company.db.execute(
        text("""
        insert into payment (no, run_no, supplier_code, amount, status)
        values ('PAY-CANVAS-A', 'RUN-CANVAS', 'A', 95.20, 'planned'),
               ('PAY-CANVAS-B', 'RUN-CANVAS', 'B', 802.50, 'planned')
    """)
    )
    company.db.execute(
        text("""
        insert into invoice (no, supplier_code, supplier_invoice_no, dedupe_key, invoice_date, fy,
                             received_on, taxable, total, status)
        values ('INV-CANVAS-A', 'A', 'A-1', 'a', '2026-11-01', '2026-27', '2026-11-02', 100, 120, 'approved'),
               ('INV-CANVAS-B', 'B', 'B-1', 'b', '2026-11-01', '2026-27', '2026-11-02', 100, 120, 'blocked')
    """)
    )
    company.db.commit()
    invited, other = _login(company, sent), _login(company, sent, "B")

    # When the supplier opens its payments.
    summary = client.get(f"{PATH}/payments/summary", headers=invited).json()
    rows = client.get(f"{PATH}/payments", headers=invited).json()["items"]

    # Then the scheduled amount and invoice list contain only its records.
    assert summary["next_date"] == "2026-11-10"
    assert Decimal(summary["next_amount"]) == Decimal("95.20")
    assert summary["paid_this_year"] is None and summary["on_hold"] == 0
    assert client.get(f"{PATH}/payments/summary", headers=other).json()["on_hold"] == 1
    assert [(row["invoice_no"], row["orders"], row["discount"]) for row in rows] == [("A-1", [], None)]


def test_finance_records_a_callback_and_uses_a_one_time_code_for_the_same_bank_candidate(
    portal_world: PortalWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Given a supplier has submitted a bank candidate with proof.
    make, _, sent = portal_world
    company = make()
    supplier = _login(company, sent)
    account = "000008765432"
    submitted = client.post(
        f"{PATH}/details/bank",
        headers={**supplier, "Idempotency-Key": "bank-canvas"},
        data={"account_no": account, "ifsc": "ABCD0123456", "proof_type": "bank_letter"},
        files={"file": PROOF},
    )
    assert submitted.status_code == 201, submitted.text
    candidate = company.db.execute(
        text("select id from supplier_bank_candidate where supplier_code = 'A'")
    ).scalar_one()
    company.db.rollback()
    finance = company.headers("Finance", "canvas")
    path = f"/api/vendors/A/bank-review/{candidate}"
    captured: list[str] = []

    def send(address: str, subject: str, body: str, **kwargs: object) -> str:
        if subject == "Verify supplier bank details":
            found = re.search(r"code is (\d{6})", body)
            assert found is not None
            captured.append(found[1])
        return "<synthetic@fixture.example>"

    monkeypatch.setattr(mail, "send_email", send)

    # When Finance tries without a callback and then records it and gets a code.
    callback = {"spoke_to": "Sample Contact, Accounts", "confirmed": True}
    assert client.get(path, headers=company.headers("Buyer", "buyer")).status_code == 403
    assert client.post(f"{path}/code", headers=finance, json={**callback, "confirmed": False}).status_code == 422
    assert (
        client.post(
            f"{path}/verify",
            headers=finance,
            data={"method": "bank_letter", "code": "000000", "confirmed_account_no": account},
        ).status_code
        == 409
    )
    issued = client.post(f"{path}/code", headers=finance, json=callback)
    assert issued.status_code == 204, issued.text
    review = client.get(path, headers=finance).json()
    assert review["callback"]["spoke_to"] == callback["spoke_to"]
    assert account not in str(review)

    # Then the verification is audited and the same code cannot verify again.
    data = {"method": "bank_letter", "code": captured[0], "confirmed_account_no": account}
    assert (
        client.post(
            f"{path}/verify", headers=finance, data={**data, "confirmed_account_no": "000008761234"}
        ).status_code
        == 422
    )
    verified = client.post(f"{path}/verify", headers=finance, data=data)
    assert verified.status_code == 200, verified.text
    assert client.post(f"{path}/verify", headers=finance, data=data).status_code == 409
    assert (
        company.db.execute(
            text("select count(*) from audit_event where action = 'supplier.bank_callback'")
        ).scalar_one()
        == 1
    )
    assert (
        company.db.execute(
            text("select account_no from supplier_bank_account where supplier_code = 'A' and verified")
        ).scalar_one()
        == account
    )


def test_rejecting_a_bank_candidate_keeps_the_current_account_live(portal_world: PortalWorld) -> None:
    # Given a supplier submits replacement details alongside a live account.
    make, _, sent = portal_world
    company = make()
    company.db.execute(
        text("""
        insert into supplier_bank_account (supplier_code, bank_code, account_no, ifsc, verified)
        values ('A', 'ABCD', '000008761234', 'ABCD0123456', true)
    """)
    )
    company.db.commit()
    supplier = _login(company, sent)
    submitted = client.post(
        f"{PATH}/details/bank",
        headers={**supplier, "Idempotency-Key": "reject-canvas"},
        data={"account_no": "000008765432", "ifsc": "ABCD0123456", "proof_type": "bank_letter"},
        files={"file": PROOF},
    )
    assert submitted.status_code == 201, submitted.text
    candidate = company.db.execute(
        text("select id from supplier_bank_candidate where supplier_code = 'A'")
    ).scalar_one()
    company.db.rollback()

    # When Finance rejects the replacement.
    result = client.post(
        f"/api/vendors/A/bank-review/{candidate}/reject",
        headers=company.headers("Finance", "reject"),
        json={"reason": "Supplier could not confirm the change"},
    )

    # Then the supplier still sees the previous account and an audited rejection.
    assert result.status_code == 204, result.text
    bank = client.get(f"{PATH}/details", headers=supplier).json()["bank"]
    assert bank["live_masked_account"] == "****1234" and bank["latest"]["status"] == "rejected"
    assert (
        company.db.execute(
            text("select count(*) from audit_event where action = 'supplier.bank_rejected'")
        ).scalar_one()
        == 1
    )


def test_portal_message_thread_uses_recipient_scope_with_a_shared_order_reference(portal_world: PortalWorld) -> None:
    # Given two suppliers get separate emails referring to the same reference.
    make, _, sent = portal_world
    company = make()
    one, other = _login(company, sent), _login(company, sent, "B")
    ids = []
    for supplier, subject in [("A", "Delivery"), ("A", "Delivery update"), ("B", "Foreign delivery")]:
        message = outbox.queue_email(
            company.db,
            to=CONTACT,
            subject=subject,
            body=subject,
            linked_type="po",
            linked_ref="PO-SHARED",
            supplier_code=supplier,
        )
        company.db.commit()
        assert outbox.deliver(company.db, message, now=START + timedelta(minutes=1)) == "sent"
        ids.append(
            company.db.execute(
                text("select id from email_message where message_id = :message"), {"message": message}
            ).scalar_one()
        )

    # When A opens a thread using the first email's ID.
    path = f"{PATH}/messages/{ids[0]}/thread"
    result = client.get(path, headers=one)

    # Then only the related message sent to A is present.
    assert result.status_code == 200, result.text
    assert [(row["id"], row["body_text"]) for row in result.json()] == [(ids[1], "Delivery update")]
    assert client.get(path, headers=other).status_code == 404


def test_dashboard_uses_an_empty_score_without_supplier_observations(portal_world: PortalWorld) -> None:
    # Given the supplier has no order, receipt or price records.
    make, _, sent = portal_world
    company = make()
    supplier = _login(company, sent)

    # When the supplier opens the dashboard.
    result = client.get(f"{PATH}/dashboard", headers=supplier)

    # Then there is no default score or fictional counter-offer.
    assert result.status_code == 200, result.text
    assert result.json()["score"] is None and result.json()["counter_offer_rfq"] is None
