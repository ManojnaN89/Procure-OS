"""GST follows delivery, and PO PDFs show the terms and awarded quote."""

import json
from decimal import Decimal

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_order_changes import _pdf_text
from test_orders import _logins, _ordered, shop  # noqa: F401 - shop fixture
from test_sourcing import Outbox, db, outbox  # noqa: F401 - fixtures

from p2p.formulas.gst import Registration
from p2p.formulas.orders import line_amounts, order_totals
from p2p.orders import dispatch, document
from p2p.platform import proposals, sod

D = Decimal
GJ_GSTIN = "24BBBBB0000B1ZP"
TN_GSTIN = "33BBBBB0000B1ZP"
NO_REGISTRATION = "No GST registration for Tamil Nadu: add one or choose the GSTIN to bill"


def _hosur(shop: Session, *, location_gstin: str | None, register: bool) -> None:
    shop.execute(
        text("update location set name = 'Hosur plant', state_code = '33', gstin = :g where code = 'WH-BLR'"),
        {"g": location_gstin},
    )
    shop.execute(text("insert into ref_gst_state values ('33', 'Tamil Nadu') on conflict do nothing"))
    shop.execute(
        text("insert into gst_registration (gstin, state_code, is_default) values (:g, '24', true)"), {"g": GJ_GSTIN}
    )
    if register:
        _register_in_tamil_nadu(shop)
    shop.commit()


def _register_in_tamil_nadu(shop: Session) -> None:
    shop.execute(
        text("insert into gst_registration (gstin, state_code, is_default) values (:g, '33', false)"), {"g": TN_GSTIN}
    )
    shop.commit()


@pytest.mark.parametrize(
    ("supplier_state", "location_gstin", "expected_tax"),
    [
        ("27", GJ_GSTIN, (D(0), D(0), D("355.59"))),
        ("33", TN_GSTIN, (D("177.80"), D("177.80"), D(0))),
    ],
)
def test_hosur_goods_use_tamil_nadu_gstin_and_tax_by_supplier_state(
    shop: Session, outbox: Outbox, supplier_state: str, location_gstin: str, expected_tax: tuple[Decimal, ...]
) -> None:
    _hosur(shop, location_gstin=location_gstin, register=True)
    shop.execute(
        text("update supplier set state_code = :s, gstin = :g where code = 'S1'"),
        {"s": supplier_state, "g": supplier_state + "AAAAA0000A1Z2"},
    )
    shop.commit()

    _, _, made = _ordered(shop, outbox)
    (po_no,) = made.pos

    assert made.held == []
    assert shop.execute(text("select buyer_gstin, cgst, sgst, igst from po")).one() == (TN_GSTIN, *expected_tax)
    pdf = " ".join(_pdf_text(document.order_document(shop, po_no, draft=True)).split())
    assert "Place of supply: Tamil Nadu (33)" in pdf and TN_GSTIN in pdf and GJ_GSTIN not in pdf


def test_a_missing_gst_registration_holds_the_order_until_someone_confirms_the_fix(
    shop: Session, outbox: Outbox
) -> None:
    _hosur(shop, location_gstin=GJ_GSTIN, register=False)
    logins = _logins(shop)
    shop.execute(text("update supplier set state_code = '33', gstin = '33AAAAA0000A1Z2' where code = 'S1'"))
    shop.commit()
    _, _, made = _ordered(shop, outbox)
    (po_no,) = made.held
    held = shop.execute(
        text("select status, hold_reason, buyer_gstin, hold_proposal_id, total, cgst, sgst from po")
    ).one()
    assert held[:3] == ("draft", NO_REGISTRATION, None)
    assert held[4:] == (D("2331.10"), D("177.80"), D("177.80"))

    with pytest.raises(dispatch.DispatchError, match="only an approved order can be sent"):
        dispatch.send_po(shop, po_no, sod.user(logins["buyer"]), tenant=shop.info["slug"])
    assert shop.execute(text("select document_id from po_version")).scalar_one() is None
    with pytest.raises(proposals.StaleError, match="No GST registration for Tamil Nadu"):
        proposals.approve(shop, held.hold_proposal_id, logins["procurement"])

    _register_in_tamil_nadu(shop)
    proposals.approve(shop, held.hold_proposal_id, logins["procurement"])
    fixed = shop.execute(text("select status, hold_reason, buyer_gstin, version, total, cgst, sgst from po")).one()
    assert fixed == ("submitted", None, TN_GSTIN, 2, *held[4:])


def test_reverse_charge_tax_uses_paise_and_is_outside_the_supplier_total_even_if_unregistered() -> None:
    regular = line_amounts(1, "100.05", "18", "33", "33")
    reverse = line_amounts(1, "100.05", "18", "27", "33", Registration.UNREGISTERED, reverse_charge=True)
    assert (reverse.tax, reverse.buyer_gst, reverse.total) == (D("0.00"), D("18.01"), D("100.05"))
    totals = order_totals([regular, reverse])
    assert (totals.cgst, totals.sgst, totals.buyer_gst, totals.total) == (D("9.00"), D("9.00"), D("18.01"), D("218.10"))


@pytest.mark.parametrize("marked_on", ["supplier", "category", "item", "hsn"])
def test_a_reverse_charge_order_excludes_buyer_gst_and_keeps_regular_lines_separate(
    shop: Session, outbox: Outbox, marked_on: str
) -> None:
    if marked_on == "supplier":
        shop.execute(text("update supplier set reverse_charge = 'Yes' where code = 'S1'"))
    elif marked_on == "category":
        shop.execute(text("update item_category set reverse_charge_default = 'Yes' where code = 'C1'"))
    elif marked_on == "item":
        shop.execute(text("update item set gst_reverse_charge = 'Yes' where code = 'B'"))
    else:
        shop.execute(text("update item set hsn_sac = '909090' where code = 'B'"))
        shop.execute(
            text("""
            insert into ref_gst_rate (kind, code_prefix, cgst, sgst, igst, effective_from, reverse_charge)
            values ('goods', '909090', 9, 9, 18, '2026-01-01', true)
        """)
        )
    shop.commit()

    _, _, made = _ordered(shop, outbox)
    taxable, buyer_gst = ("1975.50", "355.59") if marked_on in {"supplier", "category"} else ("975.50", "175.59")
    rcm = shop.execute(text("select no, total, cgst, sgst, igst from po where reverse_charge")).one()
    assert rcm[1:] == (D(taxable), D(0), D(0), D(0))
    assert shop.execute(text("select sum(cgst + sgst + igst) from po_charge")).scalar_one() == 0
    if marked_on in {"item", "hsn"}:
        assert len(made.pos) == 2
        assert shop.execute(text("select total, igst from po where not reverse_charge")).one() == (D(1180), D(180))

    pdf = " ".join(_pdf_text(document.order_document(shop, rcm.no, draft=True)).split())
    assert f"GST payable by the buyer under reverse charge: Rs {buyer_gst}" in pdf


def test_the_pdf_prints_standard_terms_and_only_the_awarded_quotes_reference(shop: Session, outbox: Outbox) -> None:
    _, rfq, made = _ordered(shop, outbox)
    (po_no,) = made.pos
    for email, supplier, number in [(9001, "S1", "NAV-32"), (9002, "S2", "OTHER-01")]:
        evidence = {"quote_sheet_fields": {"123": {"1": {"quotation_no": number, "quotation_date": "2026-11-06"}}}}
        shop.execute(
            text("""
                insert into quote_draft (rfq_no, supplier_code, email_id, status, reading, quote_no)
                values (:rfq, :supplier, :email, 'applied', cast(:reading as jsonb), :quote)
            """),
            {
                "rfq": rfq,
                "supplier": supplier,
                "email": email,
                "reading": json.dumps(evidence),
                "quote": f"{rfq}-{supplier}-R1",
            },
        )

    pdf = " ".join(_pdf_text(document.order_document(shop, po_no, draft=True)).split())
    assert "Supplier quotation NAV-32 dated 2026-11-06" in pdf and "OTHER-01" not in pdf
    for clause in (
        "Unless agreed otherwise, the late delivery penalty is 0.5%",
        "up to 5%",
        "within 7 working days of receipt",
        "Rejected goods are returned at your cost",
        "12 months from delivery",
        "The invoice must show our GSTIN",
        "cancel for non-delivery after giving notice",
        "registered office city have jurisdiction",
        "takes precedence, followed by the agreed quotation and then these terms",
    ):
        assert clause in pdf
    assert pdf.index("Order total") < pdf.index("Deliver as scheduled")
