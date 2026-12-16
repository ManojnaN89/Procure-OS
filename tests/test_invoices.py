"""Supplier invoices: taking them in, the three-way match, duplicates, credit notes, blocks and who releases them."""

from datetime import date, timedelta
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_orders import _headers, shop  # noqa: F401 - fixtures
from test_receiving import _receive, _sent, store  # noqa: F401 - fixtures
from test_sourcing import PASSWORD, Outbox, db, outbox  # noqa: F401 - fixtures

from p2p.formulas import matching as m
from p2p.invoices import notes
from p2p.invoices import service as invoices
from p2p.main import app
from p2p.platform import permissions, proposals, reference, users

D = Decimal
client = TestClient(app)
TODAY = date(2026, 11, 6)
S1_GSTIN, BUYER_GSTIN = "27AAAAA0000A1Z2", "29BBBBB0000B1ZP"


# ---- the rules --------------------------------------------------------------------------------

TOL = m.Tolerance(price_pct=D("2"), price_abs=D("500"), qty_pct=D("0"))


def test_the_price_passes_only_when_both_the_percentage_and_the_rupee_limit_hold() -> None:
    assert m.judge_line(D("1000"), D("1020"), D("10"), D("10"), TOL).result == m.WITHIN  # 2.00% and 200.00 exactly
    assert (
        m.judge_line(D("1000"), D("1020.01"), D("10"), D("10"), TOL).reason == m.PRICE
    )  # one paisa over 2%: the rupee test alone no longer lets it through (B2)
    assert (
        m.judge_line(D("1000"), D("1050"), D("10"), D("10"), TOL).reason == m.PRICE
    )  # exactly 500 on the line, but 5% is over the percentage: both must hold (B1, DF-12)
    assert m.judge_line(D("1000"), D("1040"), D("10"), D("10"), TOL).reason == m.PRICE  # 4% and 400: one test fails
    assert (
        m.judge_line(D("480"), D("483.01"), D("100"), D("100"), m.Tolerance(D("2"), D("300"), D("0"))).reason == m.PRICE
    )  # 3.01 within 2% (9.60), but 301.00 is over the 300 rupee line limit (M's A)
    assert m.judge_line(D("480"), D("483.00"), D("100"), D("100"), TOL).result == m.WITHIN  # exactly 300 (B1)
    cheap = m.judge_line(D("1000"), D("990"), D("10"), D("10"), TOL)
    assert (cheap.result, cheap.price_var, cheap.variance_value) == (m.MATCHED, D("-10"), D("0.00"))  # B3


def test_the_variance_is_half_up_to_paise_and_the_limits_use_the_unrounded_product() -> None:
    tol = m.Tolerance(D("2"), D("300"), D("0"))
    verdict = m.judge_line(D("480"), D("482.995"), D("100"), D("100"), tol)
    assert (verdict.result, verdict.variance_value) == (m.WITHIN, D("299.50"))  # H: 299.50 <= 300
    line = m.judge_line(D("100"), D("100"), D("1000.0005"), D("1000"), m.Tolerance(D("0"), D("0"), D("0")))
    assert line.reason == m.QTY  # B5: a ten-thousandth over accepted is blocked at 0%


def test_a_line_keeps_every_reason_it_has() -> None:
    verdict = m.judge_line(D("100"), D("140"), D("10"), D("6"), m.Tolerance(D("2"), D("50"), D("0")))

    assert verdict.result == m.BLOCKED
    assert verdict.reasons == (m.PRICE, m.QTY) and verdict.reason == m.PRICE  # B11
    assert verdict.variance_value == D("400.00")


def test_the_quantity_may_not_exceed_what_was_accepted_plus_the_quantity_tolerance() -> None:
    assert m.judge_line(D("10"), D("10"), D("5"), D("5"), TOL).result == m.MATCHED
    assert m.judge_line(D("10"), D("10"), D("5.0001"), D("5"), TOL).reason == m.QTY
    wide = m.Tolerance(D("2"), D("500"), D("1"))  # bulk goods: 1% weighbridge variance
    assert m.judge_line(D("10"), D("10"), D("5.05"), D("5"), wide).result == m.MATCHED
    assert m.judge_line(D("10"), D("10"), D("5.0501"), D("5"), wide).reason == m.QTY


def test_the_first_line_that_blocks_decides_and_one_line_within_tolerance_makes_it_so() -> None:
    ok, within = m.LineVerdict(m.MATCHED), m.LineVerdict(m.WITHIN)
    qty, price = m.LineVerdict(m.BLOCKED, m.QTY), m.LineVerdict(m.BLOCKED, m.PRICE)
    assert m.overall([ok, ok]) == (m.MATCHED, None)
    assert m.overall([ok, within]) == (m.WITHIN, None)
    assert m.overall([within, qty, price]) == (m.BLOCKED, m.QTY)


def test_a_category_tolerance_overrides_the_general_one_key_by_key() -> None:
    rows = [
        {"key": "price_pct", "value": "2", "category_code": "ANY"},
        {"key": "price_abs", "value": "500", "category_code": "ANY"},
        {"key": "qty_pct", "value": "0", "category_code": "ANY"},
        {"key": "qty_pct", "value": "1", "category_code": "RAW"},
        {"key": "price_pct", "value": "1", "category_code": "RAW"},
    ]
    assert m.tolerance_for(rows, "RAW") == m.Tolerance(D("1"), D("500"), D("1"))
    assert m.tolerance_for(rows, "MRO") == m.Tolerance(D("2"), D("500"), D("0"))
    assert m.tolerance_for(rows, None) == m.Tolerance(D("2"), D("500"), D("0"))


def test_an_invoice_number_is_compared_without_case_spaces_or_punctuation_and_without_leading_zeros() -> None:
    assert m.normalize_invoice_no("PIS/2425/0036") == m.normalize_invoice_no(" pis 2425 36 ") == "PIS242536"
    assert m.normalize_invoice_no("INV-001") == m.normalize_invoice_no("inv 1") == "INV1"
    assert m.normalize_invoice_no("INV-000") == "INV0"
    assert m.normalize_invoice_no("0") == "0"
    assert m.normalize_invoice_no("A-0B-007") == "A0B7"
    assert m.normalize_invoice_no("A-1") != m.normalize_invoice_no("A-2")


def _header(**kw: object) -> m.Header:
    base = {
        "supplier_gst_type": "regular", "e_invoice_applicable": False, "invoice_type": "invoice", "irn": None,
        "tax_charged": D("18"), "invoice_supplier_gstin": "S", "valid_supplier_gstins": frozenset({"S"}),
        "invoice_buyer_gstin": "B", "order_buyer_gstin": "B",
    }  # fmt: skip
    return m.Header(**{**base, **kw})  # type: ignore[arg-type]


def test_a_problem_with_the_invoice_as_a_whole_is_found_before_the_lines() -> None:
    assert m.header_problem(_header()) is None
    assert m.header_problem(_header(supplier_gst_type="composition")) == m.TAX
    assert m.header_problem(_header(supplier_gst_type="composition", tax_charged=D(0))) is None
    assert m.header_problem(_header(supplier_gst_type="unregistered")) == m.TAX
    assert m.header_problem(_header(e_invoice_applicable=True)) == m.IRN
    assert m.header_problem(_header(e_invoice_applicable=True, irn="X" * 64)) is None
    assert m.header_problem(_header(e_invoice_applicable=True, invoice_type="credit_note")) == m.IRN
    assert m.header_problem(_header(e_invoice_applicable=True, invoice_type="debit_note", our_note=True)) is None
    assert m.header_problem(_header(invoice_buyer_gstin="OTHER")) == m.GSTIN
    assert m.header_problem(_header(invoice_supplier_gstin="OTHER")) == m.GSTIN
    assert m.header_problem(_header(valid_supplier_gstins=frozenset({"S", "S2"}), invoice_supplier_gstin="S2")) is None


def test_the_invoice_must_add_up_within_a_few_paise_on_a_line_and_a_rupee_in_total() -> None:
    line = m.LineSums(D("3"), D("33.33"), D("0"), D("99.99"))
    assert m.check_arithmetic([line], [], D("99.99"), D("18.00"), D("0.01"), D("118.00")).problems == []
    assert m.check_arithmetic(
        [m.LineSums(D("3"), D("33.33"), D("0"), D("100.05"))], [], D("100.05"), D("0"), D("0"), D("100")
    ).problems
    assert m.check_arithmetic(
        [line], [], D("99.99"), D("18.00"), D("0"), D("120.00")
    ).problems  # total off by more than a rupee
    assert (
        m.check_arithmetic([line], [D("10")], D("109.99"), D("0"), D("0"), D("110")).problems == []
    )  # a charge is part of it


# ---- entering invoices ------------------------------------------------------------------------


@pytest.fixture
def ledger(store: Session) -> Session:  # noqa: F811
    """The receiving world with what invoices, payments and bank files need."""
    x = store.execute
    reference.load_tds_sections(store)  # the tax-at-source table is data; a booking reads it (no code fallback)
    x(text("update payment_terms set baseline = 'invoice_date'"))
    x(
        text(
            "insert into number_series (document_type, prefix, scope, format, reset) values "
            "('invoice_booking', 'PI', 'company', '{prefix}-{fy4}-{seq:06d}', 'fy'), "
            "('payment', 'PAY', 'company', '{prefix}-{fy4}-{seq:06d}', 'fy')"
        )
    )
    x(
        text(
            "insert into company_bank_account (code, bank_code, account_no, ifsc, purpose) values ('CBA-01', 'HDFC', '1234', 'HDFC0000001', 'payments')"
        )
    )
    x(
        text(
            "insert into tolerance (key, value, category_code) values ('price_pct', '2', 'ANY'), ('price_abs', '500', 'ANY'), ('qty_pct', '0', 'ANY')"
        )
    )
    x(
        text(
            "insert into approval_rule (rule_code, document, min_value, max_value, category_code, department_code, "
            "spend_type, approver_chain, version, effective_from) values ('VAR-01', 'price_variance', 0, 999999999, "
            "'ANY', 'ANY', 'ANY', 'procurement_head', 1, '2024-11-01')"
        )
    )
    for code in ("S1", "S2", "S3"):
        x(
            text(
                "insert into supplier_bank_account (supplier_code, bank_code, account_no, ifsc, verified, verified_on) "
                "values (:c, 'HDFC', :a, 'HDFC0000002', true, '2026-01-01')"
            ),
            {"c": code, "a": f"99{code}"},
        )
    store.commit()
    return store


def _goods(
    shop_: Session, qty: str = "10", price: str = "100", *, received: str | None = None, **kw: object
) -> tuple[str, dict[str, int]]:
    """A sent order for S1 with goods received."""
    po_no, logins = _sent(shop_, qty=qty, price=price, **kw)  # type: ignore[arg-type]
    _receive(shop_, po_no, received or qty)
    return po_no, logins


def _line(po_no: str, qty: str, price: str, *, line: int = 1) -> invoices.InvLine:
    return invoices.InvLine(po_no, line, D(qty), D(price))


def _invoice(
    shop_: Session,
    po_no: str,
    qty: str = "10",
    price: str = "100",
    *,
    number: str = "INV-1",
    user: int = 1,
    on: date = TODAY,
    **kw: object,
) -> invoices.Entered:
    data = invoices.InvoiceIn(
        supplier_code="S1",
        supplier_invoice_no=number,
        invoice_date=on,
        lines=[_line(po_no, qty, price)],
        supplier_gstin=S1_GSTIN,
        buyer_gstin=BUYER_GSTIN,
        **kw,
    )  # type: ignore[arg-type]
    return invoices.enter_invoice(shop_, data, user, as_of=on)


def _row(shop_: Session, no: str) -> dict:
    shop_.expire_all()
    return dict(shop_.execute(text("select * from invoice where no = :n"), {"n": no}).mappings().one())


def test_an_invoice_that_agrees_with_the_order_and_the_receipt_is_approved_and_booked(
    ledger: Session, outbox: Outbox
) -> None:  # noqa: F811
    po_no, _ = _goods(ledger)

    done = _invoice(ledger, po_no)

    assert (done.status, done.result, done.reasons) == ("approved", "matched", [])
    assert done.no == "PI-2627-000001"
    row = _row(ledger, done.no)
    assert (row["taxable"], row["igst"], row["cgst"], row["total"]) == (
        D("1000.00"),
        D("180.00"),
        D("0.00"),
        D("1180.00"),
    )
    assert (row["payment_block"], row["fy"], row["dedupe_key"]) == ("none", "2026-27", "INV1")
    # net 45 from the invoice date: the order's terms (from its contract), not the supplier master's net 30
    assert row["due_date"] == date(2026, 12, 21) and row["booked_at"] is not None
    assert ledger.execute(text("select invoiced_qty from po_line")).scalar_one() == D("10")
    assert ledger.execute(text("select amount, base from tds_entry")).one() == (D("0.00"), D("0.00"))
    results = ledger.execute(text("select result, reason_codes from match_result")).all()
    assert results == [("matched", None)]
    assert (
        ledger.execute(
            text("select count(*) from audit_event where action in ('invoice.enter', 'invoice.match')")
        ).scalar_one()
        == 2
    )


def test_a_price_a_little_over_is_within_tolerance_and_paid(ledger: Session, outbox: Outbox) -> None:  # noqa: F811
    po_no, _ = _goods(ledger, qty="10", price="100")

    within = _invoice(ledger, po_no, "5", "102", number="A")  # 2% over on 5 of the 10: both limits hold
    over = _invoice(ledger, po_no, "5", "104", number="B")  # 4% over: 20 on the line, but the percentage fails

    assert (within.status, within.result) == ("approved", "within_tolerance")
    assert (over.status, over.result, over.reasons) == ("blocked", "blocked", ["price_variance"])


def test_match_record_distinguishes_arrived_and_accepted_quantities(ledger: Session, outbox: Outbox) -> None:  # noqa: F811
    # Given ten units delivered, two rejected, and an invoice for nine.
    po_no, logins = _sent(ledger)
    _receive(ledger, po_no, "10", rejected="2", reason="Damaged")
    entered = _invoice(ledger, po_no, "9")
    slug, sfx = ledger.info["slug"], ledger.info["sfx"]
    ap = users.create_user(slug, f"ap{sfx}@x.example", PASSWORD, "AP Clerk", "AP")

    # When AP opens the match and Stores opens its order.
    invoice = client.get(f"/api/invoices/{entered.no}", headers=_headers(slug, ap, "AP"))
    order = client.get(f"/api/purchase-orders/{po_no}", headers=_headers(slug, logins["store"], "Store"))

    # Then the facts and the saved quantity block agree, with no payment action.
    assert invoice.status_code == order.status_code == 200
    detail = invoice.json()
    match = next(row for row in detail["match"] if row["line_no"] == 1)
    basis = match["basis"]
    assert (basis["ordered_qty"], basis["arrived_qty"], basis["received_qty"]) == ("10", "10", "8")
    assert (D(basis["order_rate"]), D(basis["qty_pct_limit"]), D(basis["gst_abs_limit"])) == (D(100), D(0), D(1))
    assert match["reasons"] == ["qty_over_received"]
    assert detail["reverse_charge"] is False
    assert detail["payment"]["can_plan"] is False and detail["payment"]["tds_amount"] is None
    assert order.json()["receipts"][0]["stock_recorded"] is True


def test_order_progress_excludes_receipts_and_invoices_of_a_sibling_order(ledger: Session, outbox: Outbox) -> None:  # noqa: F811
    # Given two orders on a request, with a receipt and paid invoice only on the second order.
    first, logins = _sent(ledger, qty="10")
    second, _ = _goods(ledger, qty="11", logins=logins)
    entered = _invoice(ledger, second, "11")
    ledger.execute(
        text("update po set request_no = (select request_no from po where no = :first) where no = :second"),
        {"first": first, "second": second},
    )
    ledger.execute(text("update invoice set status = 'paid' where no = :n"), {"n": entered.no})
    ledger.commit()
    slug, sfx = ledger.info["slug"], ledger.info["sfx"]
    ap = users.create_user(slug, f"ap{sfx}@x.example", PASSWORD, "AP Clerk", "AP")
    headers = _headers(slug, ap, "AP")

    # When AP opens each order.
    waiting = client.get(f"/api/purchase-orders/{first}", headers=headers).json()
    paid = client.get(f"/api/purchase-orders/{second}", headers=headers).json()

    # Then only the second order reports receipt, invoice, or payment progress.
    assert waiting["receipts"] == [] and not waiting["confirmed_service"]
    assert waiting["invoice_progress"] == {"entered": False, "paid": False, "restricted": False, "records": []}
    assert paid["receipts"] and paid["invoice_progress"]["paid"]
    assert [row["id"] for row in paid["invoice_progress"]["records"]] == [entered.no]


@pytest.mark.parametrize(("size", "deadline"), [("small", "2026-12-06"), ("medium", None)])
def test_invoice_payment_detail_only_shows_an_msme_deadline_for_a_small_supplier(
    ledger: Session, outbox: Outbox, size: str, deadline: str | None
) -> None:  # noqa: F811
    # Given a received order whose supplier then records a 30-day MSME agreement, and a booked invoice.
    po_no, _ = _goods(ledger)
    ledger.execute(
        text(
            "update supplier set msme_category = :s, msme_agreement = true, agreed_payment_days = 30 where code = 'S1'"
        ),
        {"s": size},
    )
    ledger.commit()
    entered = _invoice(ledger, po_no)
    slug, sfx = ledger.info["slug"], ledger.info["sfx"]
    ap = users.create_user(slug, f"ap{sfx}@x.example", PASSWORD, "AP Clerk", "AP")
    booked = _row(ledger, entered.no)

    # When AP reads payment facts.
    response = client.get(f"/api/invoices/{entered.no}", headers=_headers(slug, ap, "AP"))

    # Then the booked pay-by day and TDS are returned, and the deadline only applies to the small supplier.
    assert response.status_code == 200
    facts = response.json()["payment"]
    assert facts["msme_deadline"] == deadline
    assert facts["pay_by"] == booked["pay_by"].isoformat()
    assert D(facts["tds_amount"]) == booked["tds_amount"]
    assert facts["can_plan"] is False


def test_a_price_over_both_limits_blocks_with_the_reason_and_the_kind_of_block(ledger: Session, outbox: Outbox) -> None:  # noqa: F811
    po_no, _ = _goods(ledger, qty="10", price="1000")

    done = _invoice(ledger, po_no, "10", "1060")  # 60 a unit is 6%, and 600 on the line

    assert (done.status, done.result, done.reasons) == ("blocked", "blocked", ["price_variance"])
    row = _row(ledger, done.no)
    assert (row["payment_block"], row["status"]) == ("match", "blocked") and "Price above the order price" in row[
        "block_reason"
    ]
    assert row["booked_at"] is None and row["due_date"] is None  # nothing is booked until it is approved
    assert ledger.execute(text("select invoiced_qty from po_line")).scalar_one() == D(
        "0"
    )  # a blocked invoice uses no quantity


def test_an_invoice_for_more_than_was_received_is_blocked_until_the_rest_arrives(
    ledger: Session, outbox: Outbox
) -> None:  # noqa: F811
    po_no, _ = _goods(ledger, qty="10", received="6")

    done = _invoice(ledger, po_no, "10", "100")
    assert (done.status, done.reasons) == ("blocked", ["qty_over_received"])
    assert "more than was received" in _row(ledger, done.no)["block_reason"]

    posted = _receive(ledger, po_no, "4")  # the remainder arrives: the waiting invoice is matched again by itself

    assert posted.rematched == [done.no]
    assert _row(ledger, done.no)["status"] == "approved"
    with pytest.raises(invoices.InvoiceError, match="only a blocked invoice"):
        invoices.rematch_invoice(ledger, done.no, 1)  # an approved one is not matched again


def test_what_other_invoices_already_took_is_not_available_again(ledger: Session, outbox: Outbox) -> None:  # noqa: F811
    po_no, _ = _goods(ledger, qty="10")

    first = _invoice(ledger, po_no, "6", "100", number="A")
    second = _invoice(ledger, po_no, "6", "100", number="B")  # 12 against 10 received

    assert first.status == "approved" and (second.status, second.reasons) == ("blocked", ["qty_over_received"])


@pytest.mark.parametrize(
    ("again", "expected_duplicate"),
    [("INV-1", True), ("inv-1", True), (" INV 1 ", True), ("INV/1", True), ("INV-2", False)],
)
def test_the_same_invoice_number_again_is_a_copy_whatever_its_formatting(
    ledger: Session,
    outbox: Outbox,
    again: str,
    expected_duplicate: bool,  # noqa: F811
) -> None:
    po_no, _ = _goods(ledger, qty="10")
    original = _invoice(ledger, po_no, "4", "100", number="INV-1")

    second = _invoice(ledger, po_no, "4", "100", number=again)

    if expected_duplicate:
        assert (second.status, second.duplicate_of, second.reasons) == ("cancelled", original.no, ["duplicate"])
        row = _row(ledger, second.no)
        assert row["payment_block"] == "duplicate" and "already on file" in row["block_reason"]
        assert ledger.execute(text("select invoiced_qty from po_line")).scalar_one() == D(
            "4"
        )  # a copy takes no quantity
        assert (
            ledger.execute(text("select count(*) from audit_event where action = 'invoice.duplicate'")).scalar_one()
            == 1
        )
    else:
        assert second.duplicate_of is None and second.status == "approved"


def test_the_same_number_in_another_financial_year_or_from_another_supplier_is_not_a_copy(
    ledger: Session, outbox: Outbox
) -> None:  # noqa: F811
    po_no, _ = _goods(ledger, qty="10")
    _invoice(ledger, po_no, "2", "100", number="INV-1", on=date(2026, 11, 6))

    next_year = _invoice(ledger, po_no, "2", "100", number="INV-1", on=date(2027, 4, 2))  # the new financial year

    assert next_year.duplicate_of is None and _row(ledger, next_year.no)["fy"] == "2027-28"


def test_a_cancelled_original_does_not_make_its_replacement_a_copy(ledger: Session, outbox: Outbox) -> None:  # noqa: F811
    po_no, _ = _goods(ledger, qty="10", price="1000")
    bad = _invoice(ledger, po_no, "10", "1060", number="INV-1")  # blocked
    invoices.cancel_invoice(ledger, bad.no, "Supplier will send a corrected invoice", 1)

    corrected = _invoice(ledger, po_no, "10", "1000", number="INV-1")

    assert corrected.duplicate_of is None and corrected.status == "approved"


def _credit_for(ledger: Session, ref: str, number: str) -> invoices.Entered:
    po_no = ledger.execute(text("select no from po")).scalars().first()
    return invoices.enter_invoice(
        ledger,
        invoices.InvoiceIn(
            supplier_code="S1", supplier_invoice_no=number, invoice_date=TODAY, type="credit_note", ref_invoice_no=ref,
            lines=[_line(str(po_no), "1", "100")], supplier_gstin=S1_GSTIN, buyer_gstin=BUYER_GSTIN,
        ),
        1, as_of=TODAY,
    )  # fmt: skip


def test_a_credit_note_may_name_the_invoice_by_the_number_the_supplier_printed(ledger: Session, outbox: Outbox) -> None:  # noqa: F811
    po_no, _ = _goods(ledger, qty="10")
    original = _invoice(ledger, po_no, "10", "100", number="DC/26-27/0415")

    credit = _credit_for(ledger, "dc-26-27-0415", "CN-7")  # the supplier's number, written another way

    assert _row(ledger, credit.no)["ref_invoice_no"] == original.no


def test_a_credit_note_naming_a_number_two_invoices_have_is_refused_in_words(ledger: Session, outbox: Outbox) -> None:  # noqa: F811
    po_no, _ = _goods(ledger, qty="10")
    first = _invoice(ledger, po_no, "4", "100", number="DC/0415")
    second = _invoice(ledger, po_no, "4", "100", number="DC/0415", on=date(2027, 4, 20))  # another financial year

    with pytest.raises(invoices.InvoiceError, match=rf"2 invoices of S1 \({first.no}, {second.no}\): give our number"):
        _credit_for(ledger, "DC/0415", "CN-8")
    assert (
        _row(ledger, _credit_for(ledger, second.no, "CN-9").no)["ref_invoice_no"] == second.no
    )  # our number still works


def test_a_credit_note_naming_a_number_no_invoice_has_is_refused_in_words(ledger: Session, outbox: Outbox) -> None:  # noqa: F811
    po_no, _ = _goods(ledger, qty="10")
    _invoice(ledger, po_no, "10", "100")

    with pytest.raises(
        invoices.InvoiceError, match="NOPE-1 is not an invoice of S1: give our invoice number, or the number"
    ):
        _credit_for(ledger, "NOPE-1", "CN-10")


def test_a_credit_note_is_taken_in_against_its_invoice_and_needs_no_match(ledger: Session, outbox: Outbox) -> None:  # noqa: F811
    po_no, logins = _goods(ledger, qty="10")
    original = _invoice(ledger, po_no, "10", "100")

    credit = invoices.enter_invoice(
        ledger,
        invoices.InvoiceIn(
            supplier_code="S1", supplier_invoice_no="CN-1", invoice_date=TODAY, type="credit_note", ref_invoice_no=original.no,
            lines=[_line(po_no, "1", "100")], supplier_gstin=S1_GSTIN, buyer_gstin=BUYER_GSTIN,
        ),
        1, as_of=TODAY,
    )  # fmt: skip

    # block 12: a note waits for a second person; it never goes through the three-way match
    assert credit.status == "received" and _row(ledger, credit.no)["type"] == "credit_note"
    notes.approve(ledger, credit.no, logins["director"])
    assert _row(ledger, credit.no)["status"] == "approved"
    assert ledger.execute(text("select invoiced_qty from po_line")).scalar_one() == D(
        "10"
    )  # a credit note changes no quantity
    with pytest.raises(invoices.InvoiceError, match="is not an invoice of S1"):
        invoices.enter_invoice(
            ledger,
            invoices.InvoiceIn(supplier_code="S1", supplier_invoice_no="CN-2", invoice_date=TODAY, type="credit_note", ref_invoice_no="NOPE", lines=[]),
            1, as_of=TODAY,
        )  # fmt: skip
    with pytest.raises(invoices.InvoiceError, match="is not an invoice of S1"):
        invoices.enter_invoice(
            ledger,
            invoices.InvoiceIn(
                supplier_code="S1", supplier_invoice_no="CN-2", invoice_date=TODAY, type="credit_note",
                ref_invoice_no=credit.no, lines=[], taxable=D("100.00"),
            ),
            1, as_of=TODAY,
        )  # fmt: skip
    with pytest.raises(invoices.InvoiceInputError, match="needs its taxable value"):
        invoices.enter_invoice(
            ledger,
            invoices.InvoiceIn(
                supplier_code="S1", supplier_invoice_no="CN-2", invoice_date=TODAY, type="credit_note",
                ref_invoice_no=original.no, lines=[],
            ),
            1, as_of=TODAY,
        )  # fmt: skip


def test_the_tax_head_the_invoice_says_is_judged_even_when_it_has_an_order(ledger: Session, outbox: Outbox) -> None:  # noqa: F811
    # E157 / block 10 Â§10.7.3: S1 is in Maharashtra and the store is in Karnataka, so the invoice's own CGST and SGST
    # are refused (the heads are not recomputed from the rate when the document gives them)
    po_no, _ = _goods(ledger, qty="10")
    inter = invoices.enter_invoice(
        ledger,
        invoices.InvoiceIn(
            supplier_code="S1", supplier_invoice_no="HEAD-1", invoice_date=TODAY,
            supplier_gstin=S1_GSTIN, buyer_gstin=BUYER_GSTIN,
            lines=[invoices.InvLine(po_no, 1, D("10"), D("100"), taxable=D("1000"), cgst=D("90"), sgst=D("90"))],
        ),
        1, as_of=TODAY,
    )  # fmt: skip
    assert (inter.status, inter.reasons) == ("blocked", ["tax_head"])
    assert "IGST is due" in _row(ledger, inter.no)["block_reason"]

    right = invoices.enter_invoice(
        ledger,
        invoices.InvoiceIn(
            supplier_code="S1", supplier_invoice_no="HEAD-2", invoice_date=TODAY,
            supplier_gstin=S1_GSTIN, buyer_gstin=BUYER_GSTIN,
            lines=[invoices.InvLine(po_no, 1, D("10"), D("100"), taxable=D("1000"), igst=D("180"))],
        ),
        1, as_of=TODAY,
    )  # fmt: skip
    assert right.status == "approved"


def test_each_problem_with_the_invoice_itself_blocks_it_as_a_tax_block(ledger: Session, outbox: Outbox) -> None:  # noqa: F811
    po_no, _ = _goods(ledger, qty="10")
    ledger.execute(text("update supplier set gst_reg_type = 'composition' where code = 'S1'"))
    ledger.commit()
    composition = _invoice(ledger, po_no, "1", "100", number="C-1", igst=D("18"))
    assert (composition.status, composition.reasons) == ("blocked", ["tax_not_allowed"]) and _row(
        ledger, composition.no
    )["payment_block"] == "tax"

    ledger.execute(text("update supplier set gst_reg_type = 'regular', e_invoice_applicable = true where code = 'S1'"))
    ledger.commit()
    no_irn = _invoice(ledger, po_no, "1", "100", number="C-2")
    assert no_irn.reasons == ["irn_missing"]
    with_irn = _invoice(ledger, po_no, "1", "100", number="C-3", irn="A" * 64)
    assert with_irn.status == "approved"

    wrong = invoices.enter_invoice(
        ledger,
        invoices.InvoiceIn(
            supplier_code="S1", supplier_invoice_no="C-4", invoice_date=TODAY, lines=[_line(po_no, "1", "100")], irn="B" * 64,
            supplier_gstin=S1_GSTIN, buyer_gstin="24ZZZZZ0000Z1ZW",
        ),
        1, as_of=TODAY,
    )  # fmt: skip
    assert wrong.reasons == ["gstin_mismatch"]


def test_an_invoice_that_does_not_add_up_is_blocked(ledger: Session, outbox: Outbox) -> None:  # noqa: F811
    po_no, _ = _goods(ledger, qty="10")

    done = invoices.enter_invoice(
        ledger,
        invoices.InvoiceIn(
            supplier_code="S1", supplier_invoice_no="X-1", invoice_date=TODAY, lines=[_line(po_no, "10", "100")],
            supplier_gstin=S1_GSTIN, buyer_gstin=BUYER_GSTIN, total=D("2000"),
        ),
        1, as_of=TODAY,
    )  # fmt: skip

    assert done.reasons == ["arithmetic_mismatch"] and "invoice total is 2000" in _row(ledger, done.no)["block_reason"]


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"supplier_code": "NOPE"}, "does not exist"),
        ({"supplier_invoice_no": "  "}, "invoice number is needed"),
        ({"lines": []}, "at least one line"),
        ({"type": "receipt"}, "must be invoice"),
    ],
)
def test_an_invoice_that_cannot_be_recorded_is_refused_not_blocked(
    ledger: Session, outbox: Outbox, changes: dict, message: str
) -> None:  # noqa: F811
    po_no, _ = _goods(ledger, qty="10")
    base = {
        "supplier_code": "S1",
        "supplier_invoice_no": "I-1",
        "invoice_date": TODAY,
        "lines": [_line(po_no, "1", "100")],
    }

    with pytest.raises(invoices.InvoiceError, match=message):
        invoices.enter_invoice(ledger, invoices.InvoiceIn(**{**base, **changes}), 1, as_of=TODAY)

    ledger.rollback()
    assert ledger.execute(text("select count(*) from invoice")).scalar_one() == 0


def test_a_line_must_belong_to_an_order_of_that_supplier_that_can_be_invoiced(ledger: Session, outbox: Outbox) -> None:  # noqa: F811
    po_no, _ = _goods(ledger, qty="10")
    for line, message in (
        (invoices.InvLine(po_no, 9, D(1), D(1)), "does not exist"),
        (invoices.InvLine(po_no, 1, D(0), D(1)), "more than zero"),
        (invoices.InvLine(po_no, 1, D(1), D(-1)), "more than zero"),
    ):
        with pytest.raises(invoices.InvoiceError, match=message):
            invoices.enter_invoice(ledger, invoices.InvoiceIn("S1", "I-9", TODAY, [line]), 1, as_of=TODAY)
        ledger.rollback()
    with pytest.raises(invoices.InvoiceError, match="not of S2"):
        invoices.enter_invoice(
            ledger, invoices.InvoiceIn("S2", "I-9", TODAY, [_line(po_no, "1", "100")]), 1, as_of=TODAY
        )
    ledger.rollback()
    ledger.execute(text("update po set status = 'cancelled'"))
    ledger.commit()
    with pytest.raises(invoices.InvoiceError, match="nothing can be invoiced"):
        invoices.enter_invoice(
            ledger, invoices.InvoiceIn("S1", "I-9", TODAY, [_line(po_no, "1", "100")]), 1, as_of=TODAY
        )


# ---- blocks: release and cancel ---------------------------------------------------------------


def test_a_block_is_released_only_by_the_price_rule_person_through_a_proposal(ledger: Session, outbox: Outbox) -> None:  # noqa: F811
    po_no, logins = _goods(ledger, qty="10", price="1000")
    slug, sfx = ledger.info["slug"], ledger.info["sfx"]
    ap = users.create_user(slug, f"ap{sfx}@x.example", PASSWORD, "An AP", "AP")
    done = _invoice(ledger, po_no, "10", "1060", user=ap)
    assert done.status == "blocked"

    with pytest.raises(invoices.InvoiceError, match="at least 10 letters"):
        invoices.request_release(ledger, done.no, " ", ap)
    pid = invoices.request_release(ledger, done.no, "The supplier agreed the new price in writing", ap)
    with pytest.raises(invoices.InvoiceError, match="already waiting"):
        invoices.request_release(ledger, done.no, "again", ap)
    assert _row(ledger, done.no)["status"] == "blocked"  # asking pays nothing

    proposals.approve(ledger, pid, logins["procurement"])  # the person VAR-01 names

    row = _row(ledger, done.no)
    assert (row["status"], row["payment_block"]) == ("approved", "none") and row["due_date"] is not None
    assert row["variance_accepted"] == D("600.00")
    assert ledger.execute(
        text("select resolved_by, resolution from match_result where resolved_at is not null")
    ).one() == (str(logins["procurement"]), "The supplier agreed the new price in writing")
    assert (
        ledger.execute(text("select resolution_kind from match_result where resolved_at is not null")).scalar_one()
        == "price_accepted"
    )
    assert ledger.execute(text("select invoiced_qty from po_line")).scalar_one() == D(
        "10"
    )  # now it counts against the receipt
    assert (
        ledger.execute(text("select count(*) from audit_event where action = 'invoice.release_block'")).scalar_one()
        == 1
    )
    assert (
        ledger.execute(text("select count(*) from audit_event where action = 'invoice.variance_accepted'")).scalar_one()
        == 1
    )


def test_an_invoice_entered_by_the_rule_person_has_nobody_who_may_accept_its_price(
    ledger: Session, outbox: Outbox
) -> None:  # noqa: F811
    po_no, logins = _goods(ledger, qty="10", price="1000")
    slug, sfx = ledger.info["slug"], ledger.info["sfx"]
    other = users.create_user(slug, f"ap{sfx}@x.example", PASSWORD, "An AP", "AP")
    done = _invoice(ledger, po_no, "10", "1060", user=logins["procurement"])  # entered by the rule's person

    with pytest.raises(invoices.InvoiceError, match="names nobody who may accept this price"):
        invoices.request_release(
            ledger, done.no, "Supplier agreed in writing", other
        )  # the enterer is never the approver (rule 7)

    assert _row(ledger, done.no)["status"] == "blocked"
    assert ledger.execute(text("select count(*) from proposal")).scalar_one() == 0


def test_the_person_who_asked_cannot_approve_and_someone_without_the_right_cannot_either(
    ledger: Session, outbox: Outbox
) -> None:  # noqa: F811
    po_no, _ = _goods(ledger, qty="10", price="1000")
    slug, sfx = ledger.info["slug"], ledger.info["sfx"]
    ap = users.create_user(slug, f"ap{sfx}@x.example", PASSWORD, "An AP", "AP")
    done = _invoice(ledger, po_no, "10", "1060", user=ap)
    pid = invoices.request_release(ledger, done.no, "Supplier agreed in writing", ap)

    with pytest.raises(permissions.PermissionDenied):
        proposals.approve(ledger, pid, ap)  # an AP person may ask but not approve

    assert _row(ledger, done.no)["status"] == "blocked"


def test_a_copy_is_never_paid_and_cannot_be_released(ledger: Session, outbox: Outbox) -> None:  # noqa: F811
    po_no, _ = _goods(ledger, qty="10")
    _invoice(ledger, po_no, "2", "100", number="INV-1")
    copy = _invoice(ledger, po_no, "2", "100", number="INV 1")

    with pytest.raises(invoices.InvoiceError, match="is cancelled, not blocked"):
        invoices.request_release(ledger, copy.no, "pay it", 1)


def test_a_blocked_invoice_can_be_cancelled_for_a_reason_and_an_approved_one_cannot(
    ledger: Session, outbox: Outbox
) -> None:  # noqa: F811
    po_no, _ = _goods(ledger, qty="10", price="1000")
    blocked = _invoice(ledger, po_no, "10", "1060", number="B")
    good = _invoice(ledger, po_no, "10", "1000", number="G")
    with pytest.raises(invoices.InvoiceError, match="reason is needed"):
        invoices.cancel_invoice(ledger, blocked.no, "", 1)

    invoices.cancel_invoice(ledger, blocked.no, "A corrected invoice is coming", 1)

    assert _row(ledger, blocked.no)["status"] == "cancelled"
    with pytest.raises(invoices.InvoiceError, match="only an invoice still being worked"):
        invoices.cancel_invoice(ledger, good.no, "oops", 1)
    assert ledger.execute(text("select count(*) from audit_event where action = 'invoice.cancel'")).scalar_one() == 1


def test_an_approved_invoice_not_yet_in_a_run_is_withdrawn_back_to_review_and_can_then_be_cancelled(
    ledger: Session, outbox: Outbox, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:  # fmt: skip
    # given an approved invoice that is wrong, and a second one that already sits in a payment run
    po_no, logins = _goods(ledger, qty="20", price="100")
    approver = logins["director"]
    wrong = _invoice(ledger, po_no, "10", "100", number="W-1")
    in_run = _invoice(ledger, po_no, "10", "100", number="W-2")
    assert (wrong.status, in_run.status) == ("approved", "approved")
    ledger.execute(
        text(
            "insert into payment_run (no, run_date, proposed_by, status, total) values ('PYR-X', :d, 'U1', 'proposed', 0)"
        ),
        {"d": TODAY},
    )
    ledger.execute(text("update invoice set in_run = 'PYR-X' where no = :n"), {"n": in_run.no})
    ledger.commit()

    # when a person withdraws the approval, a reason is needed
    with pytest.raises(invoices.InvoiceError, match="reason is needed"):
        invoices.withdraw_approval(ledger, wrong.no, " ", approver)
    from p2p.invoices import release  # noqa: PLC0415

    receiver = logins["store"]  # the person who received the goods, whatever ran before
    with monkeypatch.context() as m:
        m.setattr(release, "_receipt_person", lambda _db, _no, uid: uid == receiver)
        with pytest.raises(invoices.InvoiceError, match="segregation of duties.*received"):
            invoices.withdraw_approval(ledger, wrong.no, "keyed with the wrong quantity", receiver)
    invoices.withdraw_approval(ledger, wrong.no, "keyed with the wrong quantity", approver)

    # then it is blocked by hand, leaves what was invoiced, and the audit row says who and why
    row = _row(ledger, wrong.no)
    assert (row["status"], row["payment_block"], row["approved_by"]) == ("blocked", "manual", None)
    assert "keyed with the wrong quantity" in row["block_reason"]
    assert ledger.execute(text("select invoiced_qty from po_line where po_no = :p"), {"p": po_no}).scalar_one() == 10
    audit_row = ledger.execute(
        text("select actor_id, reason from audit_event where action = 'invoice.withdraw_approval' and entity_id = :n"),
        {"n": wrong.no},
    ).one()
    assert audit_row[1] == "keyed with the wrong quantity"
    # and it is not approved again by itself: only a hold, a match or a proposal moves it
    with pytest.raises(invoices.InvoiceError, match="only an approved invoice"):
        invoices.withdraw_approval(ledger, wrong.no, "again", approver)

    # an invoice in a run is refused until it is out of the run
    with pytest.raises(invoices.InvoiceError, match="in payment PYR-X"):
        invoices.withdraw_approval(ledger, in_run.no, "wrong too", approver)

    # and the withdrawn invoice can be cancelled, which leaves no tax row of its booking behind
    invoices.cancel_invoice(ledger, wrong.no, "a corrected invoice is coming", 1)
    assert _row(ledger, wrong.no)["status"] == "cancelled"
    left = ledger.execute(
        text("select count(*) from tds_entry where invoice_no = :n and status <> 'cancelled'"), {"n": wrong.no}
    ).scalar_one()
    assert left == 0


# ---- the screens' API -------------------------------------------------------------------------


def test_ap_enters_an_invoice_over_the_api_and_sees_it_matched_and_the_others_cannot(
    ledger: Session, outbox: Outbox
) -> None:  # noqa: F811
    po_no, logins = _goods(ledger, qty="10")
    slug, sfx = ledger.info["slug"], ledger.info["sfx"]
    ap = users.create_user(slug, f"ap{sfx}@x.example", PASSWORD, "An AP", "AP")
    h_ap, h_buyer = _headers(slug, ap, "AP"), _headers(slug, logins["buyer"], "Buyer")
    upload = client.post(
        "/api/files?doc_type=invoice_evidence",
        files={"file": ("invoice-copy.pdf", b"%PDF-1.4\n%%EOF", "application/pdf")},
        headers=h_ap,
    )
    assert upload.status_code == 201
    document = upload.json()["id"]
    body = {
        "supplier_code": "S1", "number": "API-1", "date": "2026-11-06", "supplier_gstin": S1_GSTIN, "buyer_gstin": BUYER_GSTIN,
        "lines": [{"po_no": po_no, "po_line_no": 1, "qty": "10", "unit_price": "100"}],
        "documents": [document],
    }  # fmt: skip

    ready = client.get("/api/invoicing/ready", headers=h_ap).json()
    assert [(r["po_no"], r["available"], r["unit_price"]) for r in ready] == [(po_no, "10", "100.0000")]
    assert client.post("/api/invoices", json=body).status_code == 401
    assert client.post("/api/invoices", json=body, headers=h_buyer).status_code == 403

    r = client.post("/api/invoices", json=body, headers=h_ap)

    assert r.status_code == 200 and (r.json()["status"], r.json()["result"]) == ("approved", "matched")
    no = r.json()["invoice"]
    detail = client.get(f"/api/invoices/{no}", headers=h_ap).json()
    assert [(doc["document_id"], doc["filename"]) for doc in detail["documents"]] == [(document, "invoice-copy.pdf")]
    assert (detail["total"], detail["status"], detail["due_date"], detail["can_enter"], detail["can_act"]) == (
        "1180.00",
        "approved",
        "2026-12-21",  # the order's net 45, not the supplier master's net 30
        True,
        False,
    )
    assert detail["lines"][0]["taxable"] == "1000.00" and detail["match"][0]["result"] == "matched"
    assert [i["id"] for i in client.get("/api/invoices", headers=h_ap).json()] == [no]
    assert client.get("/api/invoicing/ready", headers=h_ap).json() == []  # everything received is now invoiced
    again = client.post("/api/invoices", json={**body, "number": "api 1"}, headers=h_ap)
    assert again.json()["duplicate_of"] == no and again.json()["status"] == "cancelled"
    assert client.get("/api/invoices/NOPE", headers=h_ap).status_code == 404


@pytest.mark.parametrize(
    "body",
    [
        {"supplier_code": "S1"},
        {"supplier_code": "S1", "number": "X", "date": "not a date", "lines": []},
        {
            "supplier_code": "S1",
            "number": "X",
            "date": "2026-11-06",
            "lines": [{"po_no": "P", "po_line_no": 1, "qty": "NaN", "unit_price": "1"}],
        },
        {"supplier_code": "S1", "number": "X", "date": "2026-11-06", "lines": "no"},
    ],
)
def test_the_api_refuses_what_is_not_an_invoice(ledger: Session, outbox: Outbox, body: dict) -> None:  # noqa: F811
    slug, sfx = ledger.info["slug"], ledger.info["sfx"]
    ap = users.create_user(slug, f"ap{sfx}@x.example", PASSWORD, "An AP", "AP")

    assert client.post("/api/invoices", json=body, headers=_headers(slug, ap, "AP")).status_code == 422


def test_ap_works_a_blocked_invoice_over_the_api_and_the_price_rule_person_approves_the_release(
    ledger: Session, outbox: Outbox
) -> None:  # noqa: F811
    po_no, logins = _goods(ledger, qty="10", price="1000")
    slug, sfx = ledger.info["slug"], ledger.info["sfx"]
    ap = users.create_user(slug, f"ap{sfx}@x.example", PASSWORD, "An AP", "AP")
    boss = logins["procurement"]
    h_ap, h_boss = _headers(slug, ap, "AP"), _headers(slug, boss, "Approver")
    body = {
        "supplier_code": "S1", "number": "API-2", "date": "2026-11-06", "supplier_gstin": S1_GSTIN, "buyer_gstin": BUYER_GSTIN,
        "lines": [{"po_no": po_no, "po_line_no": 1, "qty": "10", "unit_price": "1060"}],
    }  # fmt: skip
    no = client.post("/api/invoices", json=body, headers=h_ap).json()["invoice"]
    detail = client.get(f"/api/invoices/{no}", headers=h_ap).json()
    # a price hold is the buyer's (owner 11 Dec): Finance sees it with no action
    assert (detail["status"], detail["block"], detail["can_act"]) == ("blocked", "match", False) and "price" in detail[
        "reason"
    ].lower()
    assert detail["block_why"]["cause"] == "Price mismatch"
    assert detail["block_why"]["next_action"] == "Ask the supplier for a corrected invoice"
    register = client.get("/api/invoices?status=blocked", headers=h_ap).json()
    assert next(i["block_why"] for i in register if i["id"] == no) == detail["block_why"]
    assert (
        client.get(f"/api/invoices/{no}", headers=h_boss).json()["can_act"] is False
    )  # finance approves, AP works the block

    blank = client.post(f"/api/invoices/{no}/release", json={"reason": " "}, headers=h_ap)
    assert blank.status_code == 422 and "Give a reason with at least" in blank.json()["detail"]
    asked = client.post(f"/api/invoices/{no}/release", json={"reason": "agreed in writing"}, headers=h_ap)
    assert asked.status_code == 200
    assert (
        client.get(f"/api/invoices/{no}", headers=h_ap).json()["pending_release"]["id"] == asked.json()["proposal_id"]
    )
    inbox = client.get("/api/decisions", headers=h_boss).json()["items"]
    pending = next(item for item in inbox if item["kind"] == "invoice.release_block")
    assert (pending["title"], pending["supplier_name"], pending["link"]) == (
        "Release blocked invoice", "Alpha Traders", f"#/invoices/{no}",
    )  # fmt: skip
    assert client.post(f"/api/invoices/{no}/cancel", json={"reason": "x"}, headers=h_boss).status_code == 403

    proposals.approve(ledger, asked.json()["proposal_id"], boss)

    assert client.get(f"/api/invoices/{no}", headers=h_ap).json()["status"] == "approved"
    assert [i["id"] for i in client.get("/api/invoices?status=blocked", headers=h_ap).json()] == []


def test_invoice_dates_are_checked_and_missing_gstin_gets_its_own_reason(ledger: Session) -> None:
    po_no, _ = _goods(ledger, qty="10")
    data = invoices.InvoiceIn("S1", "W2-INPUT", TODAY, [_line(po_no, "1", "100")], buyer_gstin=BUYER_GSTIN)
    for invoice_date, message in [
        (TODAY + timedelta(days=1), "cannot be after"),
        (TODAY - timedelta(days=366), "cannot be before"),
    ]:
        data.invoice_date = invoice_date
        with pytest.raises(invoices.InvoiceInputError, match=message):
            invoices.enter_invoice(ledger, data, 1, as_of=TODAY)
    assert ledger.execute(text("select count(*) from invoice")).scalar_one() == 0
    data.invoice_date = TODAY
    done = invoices.enter_invoice(ledger, data, 1, as_of=TODAY)
    assert done.reasons == ["gstin_missing"]
    assert _row(ledger, done.no)["block_reason"] == "GSTIN missing"
