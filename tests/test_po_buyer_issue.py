"""The buyer's own issue approves a catalog order up to Rs 1,00,000; every other order goes to a person (owner, 15 Dec,
L2-40). The rows: PO-04 (catalog, up to Rs 1,00,000: buyer), PO-05 (catalog, above: the head), PO-03 (any other order,
any value: the head). A company without them keeps the touchless-only reading (test_po_tiers.py)."""

from decimal import Decimal

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_orders import shop  # noqa: F401 - fixtures
from test_po_tiers import _gate, _order, _po, tiers  # noqa: F401 - fixtures
from test_sourcing import Outbox, db, outbox  # noqa: F401 - fixtures

from p2p.formulas import touchless as tl
from p2p.orders import touchless

D = Decimal
ROWS = [
    # code, min, max, spend type, chain
    ("PO-01", "0.00", "100000.00", "ANY", "buyer"),
    ("PO-02", "100000.01", "999999999.00", "ANY", "procurement_head"),
    ("PO-03", "0.00", "999999999.00", "non_catalog", "procurement_head"),
    ("PO-04", "0.00", "100000.00", "catalog", "buyer"),
    ("PO-05", "100000.01", "999999999.00", "catalog", "procurement_head"),
]


@pytest.fixture
def issuing(tiers: Session) -> Session:  # noqa: F811
    """The order world with the company's rows for the buyer's own issue."""
    tiers.execute(text("delete from approval_rule where document = 'po'"))
    for code, low, high, spend, chain in ROWS:
        tiers.execute(
            text(
                "insert into approval_rule (rule_code, document, min_value, max_value, category_code, department_code, "
                "spend_type, approver_chain, version, effective_from) values (:c, 'po', :lo, :hi, 'ANY', 'ANY', :sp, "
                ":ch, 1, '2024-11-01')"
            ),
            {"c": code, "lo": low, "hi": high, "sp": spend, "ch": chain},
        )
    tiers.commit()
    return tiers


@pytest.mark.parametrize(
    ("sources", "spend"),
    [
        ([("contract", "K1")], "catalog"),
        ([("direct", "reorder"), ("contract", "K1")], "catalog"),
        ([("contract", "price_list")], "non_catalog"),  # a listed price with no contract behind it (DF-09)
        ([("contract", None)], "non_catalog"),
        ([("direct", "single_source")], "non_catalog"),
        ([("direct", "emergency")], "non_catalog"),
        ([("award", "Q-1")], "non_catalog"),  # an order from an RFQ award
        ([("contract", "K1"), ("award", "Q-1")], "non_catalog"),  # one such line makes the order one
        ([], "non_catalog"),
    ],
)
def test_an_order_is_catalog_only_when_every_line_is_on_a_contract_or_a_safe_reorder(
    sources: list[tuple[str, str | None]], spend: str
) -> None:
    assert tl.spend_type([tl.route_of(source, ref) for source, ref in sources]) == spend


def test_given_a_contract_order_the_touchless_tests_did_not_pass_when_it_is_made_then_the_buyers_issue_approves_it(
    issuing: Session, outbox: Outbox
) -> None:  # noqa: F811
    po = _order(issuing, "R-B1", "RM-01", "50", "650")  # 32,500 before tax; the autonomy gate is not automatic

    row = _po(issuing, po)

    assert (row["status"], row["touchless"], row["rule_code"], row["approval_tier"]) == (
        "approved",
        False,
        "PO-04",
        "buyer",
    )
    assert "the buyer's own issue is the approval" in row["decision_reason"]
    assert issuing.execute(text("select count(*) from po_approval_step where po_no = :n"), {"n": po}).scalar_one() == 0
    assert [m for m in outbox.sent if "Purchase order" in m["subject"]] == []  # the buyer sends it
    approved_by = issuing.execute(text("select approved_by from po_approved_version where po_no = :n"), {"n": po})
    assert approved_by.scalar_one() == f"buyer:{row['buyer']}"
    actions = issuing.execute(
        text("select action from audit_event where entity_id = :n and action like 'po.%'"), {"n": po}
    )
    assert "po.buyer_issue_approved" in set(actions.scalars())


def test_given_a_catalog_order_above_a_lakh_when_it_is_made_then_the_head_approves_it(
    issuing: Session, outbox: Outbox
) -> None:  # noqa: F811
    row = _po(issuing, _order(issuing, "R-B2", "Z", "1", "100000.01"))

    assert (row["status"], row["rule_code"], row["approval_tier"]) == ("submitted", "PO-05", "procurement_head")


def test_given_a_catalog_order_of_exactly_a_lakh_when_it_is_made_then_the_buyers_issue_approves_it(
    issuing: Session, outbox: Outbox
) -> None:  # noqa: F811
    row = _po(issuing, _order(issuing, "R-B3", "Z", "1", "100000.00"))

    assert (row["status"], row["rule_code"]) == ("approved", "PO-04")


def test_given_a_small_order_with_no_contract_behind_it_when_it_is_made_then_the_head_approves_and_the_band_is_honest(
    issuing: Session, outbox: Outbox
) -> None:  # noqa: F811
    """L2-40: a Rs 7,680 order not on a contract went to 'PO-02, Above Rs 1,00,000'."""
    issuing.execute(
        text("insert into item_single_source (item_code, supplier_code, reason) values ('Z', 'S1', 'only')")
    )
    issuing.commit()

    row = _po(issuing, _order(issuing, "R-B4", "Z", "1", "7680", contract=False))

    assert (row["status"], row["rule_code"], row["approval_tier"]) == ("submitted", "PO-03", "procurement_head")
    assert "Above" not in row["decision_reason"] and "PO-03 v1" in row["decision_reason"]
    assert issuing.execute(
        text("select role from po_approval_step where po_no = :n"), {"n": row["no"]}
    ).scalar_one() == ("procurement_head")


def test_the_buyer_who_asked_for_the_goods_is_not_covered_by_their_own_issue(issuing: Session, outbox: Outbox) -> None:  # noqa: F811
    po = _order(issuing, "R-B5", "Z", "10", "100")
    buyer = _po(issuing, po)["buyer"]
    assert touchless.buyer_may_issue(issuing, po) is True

    issuing.execute(text("update request set requester = :b"), {"b": buyer})
    issuing.commit()

    assert touchless.buyer_may_issue(issuing, po) is False


def test_given_a_contract_order_with_an_advance_when_it_is_made_then_the_head_approves_it(
    issuing: Session, outbox: Outbox
) -> None:  # noqa: F811
    """A test that needs a person (an advance in the terms) is not covered by the buyer's own issue."""
    issuing.execute(text("update payment_terms set advance_pct = 30"))
    issuing.commit()

    row = _po(issuing, _order(issuing, "R-B6", "RM-01", "50", "650"))

    assert row["status"] == "submitted" and "an advance of 30% is agreed" in row["touchless_note"]
    assert row["rule_code"] == "PO-02"  # moved up past the buyer's band


def test_given_a_touchless_order_when_it_is_made_then_the_rule_still_sends_it_with_no_buyer(
    issuing: Session, outbox: Outbox
) -> None:  # noqa: F811
    _gate(issuing)

    row = _po(issuing, _order(issuing, "R-B7", "RM-01", "50", "650"))

    assert (row["status"], row["touchless"]) == ("sent", True)
