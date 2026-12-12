"""Wave-4 review fixes (12 Dec): the supplier selection names a figure once."""

from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal

from p2p.formulas import selection as sel
from p2p.formulas.selection_explain import QuoteFacts, explain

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
