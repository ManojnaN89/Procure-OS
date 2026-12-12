"""Wave-4 review fixes (12 Dec): the supplier selection names a figure once, and the Autopilot limit is judged on the
added-up value of a split purchase."""

from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import text
from sqlalchemy.orm import Session
from test_autopilot_po_release import _draft
from test_autopilot_policy import TODAY as AP_TODAY
from test_orders import shop  # noqa: F401 - fixture
from test_small_decisions import _rules
from test_sourcing import Outbox, db, outbox  # noqa: F401 - fixtures
from test_w4_integration import _second_draft

from p2p.formulas import selection as sel
from p2p.formulas.selection_explain import QuoteFacts, explain
from p2p.orders import autopilot_release

# ---- 6. the supplier selection explanation shows a figure once ---------------------------------------------------------

ON = date(2026, 11, 6)
RULE = sel.SelectionRule(3, "weighted", sel.Weights(Decimal(10), Decimal(40), Decimal(40), Decimal(10)), (), True)


def _offer(code: str, cost: str, score: str, parts: dict[str, Decimal], **facts: str) -> QuoteFacts:
    candidate = replace(sel.Candidate(code, Decimal(cost), 4, Decimal("88.1")), score=Decimal(score))
    return QuoteFacts(
        candidate, f"Vendor {code}", f"Q-{code}", Decimal("18.00"),
        Decimal(cost) + Decimal("18.00"), Decimal(cost), "Net 30", 30, "active", rank=1, parts=parts, **facts,  # type: ignore[arg-type]
    )  # fmt: skip


def test_the_on_time_figure_of_a_stronger_delivery_history_is_shown_once() -> None:
    # Given a weighted winner whose delivery history (97% on time) is what puts it ahead
    a = _offer("A", "110.00", "94.0", {"delivery": Decimal("1")}, on_time="97", accepted="99.5")
    b = replace(_offer("B", "100.00", "85.0", {"delivery": Decimal("0.6")}), rank=2)
    # When the recommendation is explained
    got = explain(
        [a, b], RULE, as_of=ON, need_by=ON + timedelta(days=5), input_credit=True, recommended=["A"], decision=""
    )
    # Then "97% on time" is in the reasons once, with the receipt record, and the factor is named without it
    assert sum("97% on time" in reason for reason in got["reasons"]) == 1
    assert "97% on time across recorded receipts" in got["reasons"]
    assert "Stronger delivery history" in got["reasons"]


# ---- 4. the Autopilot limit on the added-up value of a split purchase --------------------------------------------------


def test_two_orders_each_within_the_autopilot_limit_but_over_it_together_go_to_approval(
    shop: Session,  # noqa: F811
    outbox: Outbox,  # noqa: F811
) -> None:
    # Given the split rule (7 days), one wide PO-01 band up to Rs 1,50,000 (so no band is crossed), Autopilot's limit of
    # Rs 50,000, and an Autopilot order of Rs 50,000 to S1 for item A drafted today
    _rules(shop)
    shop.execute(
        text(
            "update approval_rule set min_value = case rule_code when 'PO-01' then 0 when 'PO-02' then 150000.01 "
            "else 500000.01 end, max_value = case rule_code when 'PO-01' then 150000 when 'PO-02' then 500000 "
            "else 999999999 end where document = 'po'"
        )
    )
    shop.commit()
    first = _draft(shop, number="PR-AP-6")
    shop.execute(
        text("update po set created_at = cast(:d as timestamptz) where no = :n"),
        {"d": f"{AP_TODAY} 09:00+05:30", "n": first},
    )
    shop.commit()
    assert autopilot_release.find(shop, first, 1)["state"] == "held"  # type: ignore[index]

    # When Autopilot drafts a second Rs 50,000 order of the same item from the same supplier the same day
    second = _second_draft(shop, "PR-AP-8")

    # Then, added up (Rs 1,00,000), it is over the limit: not held for release, submitted to its approvers
    release = autopilot_release.find(shop, second, 1)
    assert release is not None and release["state"] == "awaiting_approval"
    status = shop.execute(text("select status from po where no = :n"), {"n": second}).scalar()
    assert status == "submitted"
    # and the audit row of the decision says which value the limit was checked against
    (after,) = (
        shop.execute(
            text("select after from audit_event where action = 'autopilot.po_prepare' and entity_id = :n"),
            {"n": second},
        )
        .scalars()
        .all()
    )
    assert after["state"] == "awaiting_approval"
    assert after["limit"]["orders"] == [first]
    assert (Decimal(after["limit"]["value"]), Decimal(after["limit"]["own"])) == (Decimal("100000"), Decimal("50000"))
    # no band was crossed, so it is the limit, not the split band check, that stopped it
    assert not shop.execute(
        text(
            "select 1 from audit_event where action = 'po.split_check' and entity_id = :n and after->>'released' = 'false'"
        ),
        {"n": second},
    ).first()
