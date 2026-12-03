from datetime import date
from decimal import Decimal
from unittest.mock import MagicMock

from p2p.formulas import selection
from p2p.invoices import price_measures
from p2p.orders import quotes, selection_rule

D = Decimal
ON = date(2026, 12, 3)


def test_standard_rate_converts_to_the_document_unit_only_with_a_stored_factor(
    monkeypatch,
):
    # Given a price per piece and an order for boxes of 12.
    db = MagicMock()
    db.execute.return_value.scalar.side_effect = ["NOS", 2, "NOS"]
    db.execute.return_value.__iter__.return_value = iter([])
    monkeypatch.setattr(
        price_measures.standard_prices, "in_force", lambda db, item, on: D("8.50")
    )
    factor = MagicMock(side_effect=[D(12), None])
    monkeypatch.setattr(price_measures.erp_uom, "factor", factor)

    # When the item is shown first in boxes and then in an unknown unit.
    boxes = price_measures.standard_for(db, "WIDGET", "BOX", ON)
    unknown = price_measures.standard_for(db, "WIDGET", "CRATE", ON)

    # Then standard price is per box and the unknown unit has no comparison.
    assert boxes == price_measures.Standard(D("102.00"), 2, "BOX")
    assert unknown is None


def test_order_preview_weights_the_percentage_by_standard_value_and_omits_unknown_standards(
    monkeypatch,
):
    # Given two priced lines with different standard values and a third with no standard.
    db = MagicMock()
    db.execute.return_value.mappings.return_value = [
        {
            "line_no": 1,
            "item_code": "COPPER",
            "uom": "KGS",
            "qty": D(40),
            "taxable": D(35200),
            "on_date": ON,
        },
        {
            "line_no": 2,
            "item_code": "SEAL",
            "uom": "NOS",
            "qty": D(10),
            "taxable": D(100),
            "on_date": ON,
        },
        {
            "line_no": 3,
            "item_code": "UNKNOWN",
            "uom": "NOS",
            "qty": D(10),
            "taxable": D(700),
            "on_date": ON,
        },
    ]
    standards = {
        "COPPER": price_measures.Standard(D(850), 1, "KGS"),
        "SEAL": price_measures.Standard(D(20), 2, "NOS"),
    }
    monkeypatch.setattr(
        price_measures, "standard_for", lambda db, item, uom, on: standards.get(item)
    )

    # When a buyer reads the order before receipt.
    result = price_measures.order_preview(db, "PO-DEMO-01")

    # Then the sign, date-specific version and weighted total can be shown without booking PPV.
    assert result["lines"][1] == {
        "amount": "1200.00",
        "pct": "3.5",
        "standard": "850",
        "actual": "880.0000",
        "version": 1,
        "uom": "KGS",
    }
    assert result["lines"][2]["amount"] == "-100.00"
    assert result["total"] == {"amount": "1100.00", "pct": "3.2"}
    assert result["missing"] == 1


def test_invoice_match_compares_the_invoiced_taxable_price_with_the_standard(
    monkeypatch,
):
    # Given an invoice still at match, with a zero standard and a line with zero quantity.
    db = MagicMock()
    db.execute.return_value.mappings.return_value = [
        {
            "line_no": 1,
            "item_code": "BRACKET",
            "uom": "KGS",
            "qty": D(3),
            "taxable": D("127.50"),
            "booked_on": None,
        },
        {
            "line_no": 2,
            "item_code": "BRACKET",
            "uom": "KGS",
            "qty": D(0),
            "taxable": D(0),
            "booked_on": None,
        },
    ]
    standard = MagicMock(return_value=price_measures.Standard(D(0), 2, "KGS"))
    monkeypatch.setattr(price_measures, "standard_for", standard)

    # When AP reads the match.
    result = price_measures.invoice_preview(db, "INV-DEMO-01", ON)

    # Then PPV uses the invoice's rate and its business date, and a zero baseline has no percentage.
    assert result[1]["amount"] == "127.50"
    assert result[1]["actual"] == "42.5000"
    assert result[1]["pct"] is None
    assert 2 not in result
    standard.assert_called_once_with(db, "BRACKET", "KGS", ON)


def test_ppv_report_groups_both_offsets_and_overspend_and_uses_the_business_month():
    # Given accounting entries across two items and two suppliers.
    db = MagicMock()
    db.execute.return_value.mappings.return_value = [
        {"item_code": "A", "supplier_code": "X", "amount": D("40.02")},
        {"item_code": "A", "supplier_code": "Y", "amount": D("-3.25")},
        {"item_code": "B", "supplier_code": "X", "amount": D("-1.01")},
    ]
    db.execute.return_value.one.return_value = (D("35.76"), 1)

    # When the report and tile read the same month.
    ppv = price_measures.measures(
        db, measure="ppv", on_from=ON.replace(day=1), on_to=ON
    )["ppv"]
    monthly = price_measures.monthly_ppv(db, ON)

    # Then each breakdown adds up to the accounting total.
    assert ppv["by_item"] == [
        {"code": "A", "total": "36.77"},
        {"code": "B", "total": "-1.01"},
    ]
    assert ppv["by_supplier"] == [
        {"code": "X", "total": "39.01"},
        {"code": "Y", "total": "-3.25"},
    ]
    assert ppv["total"] == monthly["amount"] == "35.76"
    assert monthly["above"] == 1
    assert db.execute.call_args.args[1] == {"period": "2026-12", "today": ON}


def test_recommendation_uses_recorded_facts_and_keeps_dropped_quote_reasons(
    monkeypatch,
):
    # Given a recommendation with history and quoted terms, a dearer offer, and an expired offer.
    db = MagicMock()
    rule = selection.SelectionRule(
        1, "total_cost", selection.Weights(D(1), D(0), D(0), D(0)), (), True
    )
    winner = quotes.Offer("A", "Aster", "Q1", 1, D(88), D(0), D(88), D(880), D(10), 2,
                          charges=D(20), tax=D(90), landed=D(990), cost=D(900), rank=1,
                          delivery_date=date(2026, 12, 5))  # fmt: skip
    other = quotes.Offer(
        "B", "Birch", "Q2", 1, D(90), D(0), D(90), D(900), D(10), 3, cost=D(920), rank=2
    )
    expired = quotes.Offer("C", "Cedar", "Q3", 1, D(79), D(0), D(79), D(790), D(10), None,
                           flags=["expired on 02 December 2026"], cost=D(790))  # fmt: skip
    comparison_facts = {
        "as_of": ON.isoformat(), "input_credit": True, "recommended": ["A"],
        "offers": [
            {"quote": "Q1", "dropped": [], "on_time": "96"},
            {"quote": "Q2", "dropped": [], "on_time": "90"},
            {"quote": "Q3", "dropped": expired.flags},
        ],
        "trial": {"offers": {"Q1": {"credit_days": 45}, "Q2": {"credit_days": 30}}},
    }  # fmt: skip
    line = quotes.LineComparison(1, 1, "WIDGET", "Widget", D(10), "NOS", date(2026, 12, 8),
                                 [winner, other, expired], "A", "Lowest total cost")  # fmt: skip
    object.__setattr__(line, "explanation", comparison_facts)
    comparison = quotes.Comparison("RFQ-DEMO-01", 2, 3, 3, [], [line], [
        {"quote_no": "Q1", "valid_until": date(2026, 12, 9)},
    ])  # fmt: skip
    monkeypatch.setattr(selection_rule, "rule_for", lambda db, on: rule)
    monkeypatch.setattr(
        price_measures,
        "standard_for",
        lambda *args: price_measures.Standard(D(85), 1, "NOS"),
    )

    # When the existing ranked comparison is explained.
    result = selection_rule.shown_explanations(db, comparison)[1]

    # Then the recommendation includes concrete comparisons and leaves unquoted warranty out.
    reasons = " ".join(result["Q1"]["why"])
    assert all(phrase in reasons for phrase in ("GST credit", "freight", "3 days before need-by", "45 days credit",
                                               "vs 30 days", "6 days left", "96%", "vs 90%", "Meets must-haves"))  # fmt: skip
    assert "warranty" not in reasons
    assert result["Q1"]["ppv"]["amount"] == "30.00"
    assert "dearer than the recommended quote" in result["Q2"]["why_not"][0]
    assert result["Q3"]["why_not"] == expired.flags
    assert line.recommended == "A"
