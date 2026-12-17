from datetime import date
from decimal import Decimal
from unittest.mock import Mock

import pytest
from sqlalchemy.orm import Session

from p2p.approvals import budget_periods
from p2p.formulas import matching
from p2p.formulas.calendar import BusinessCalendar
from p2p.formulas.payment import bank_return_reason
from p2p.formulas.words import unit_words
from p2p.invoices import runs, service
from p2p.platform import decisions, exceptions, workspace_api
from p2p.platform.boards import finance
from p2p.platform.boards.common import Env
from p2p.platform.routing import TenantContext


def test_a_blocked_invoice_explains_whole_and_fractional_quantities_without_padding() -> None:
    verdicts = [
        matching.LineVerdict("blocked", qty_var=Decimal(qty), reasons=(matching.QTY,)) for qty in ("6.0000", "1.2500")
    ]
    shown = service._explain(matching.QTY, [{"line_no": 1}, {"line_no": 2}], verdicts, [], [])
    assert shown.endswith("line 1 by 6, line 2 by 1.25")
    assert [unit_words(unit) for unit in ("NOS", "kgs", "PAL", None)] == ["pcs", "kg", "PAL", ""]


def test_a_bank_return_reads_in_words_without_the_code_and_keeps_the_banks_detail() -> None:
    assert bank_return_reason("(R03)") == "Account could not be located"
    shown = bank_return_reason("The beneficiary IFSC does not match the account (R03).")
    assert shown == "The beneficiary IFSC does not match the account. Account could not be located."
    assert bank_return_reason(shown) == shown
    assert bank_return_reason("See bank statement") == "See bank statement"


def test_exceptions_name_the_proposal_subject_and_keep_the_original_link(monkeypatch: pytest.MonkeyPatch) -> None:
    stored = {
        "id": 6,
        "action": "budget.adjust",
        "status": "pending",
        "summary": "Add Rs 1,000 to cost centre CC-TRY account 1410 for December",
        "payload": {"from": {"cost_centre_code": "CC-TRY"}, "to": None},
        "required_permission": "budget.manage",
        "created_at": date(2026, 12, 4),
        "value": None,
        "proposed_by_type": "agent",
    }
    db = Mock(spec=Session)
    db.execute.return_value = [("Finance",)]
    monkeypatch.setattr(exceptions, "_rows", lambda *_: [stored])
    monkeypatch.setattr(budget_periods, "adjustment_words", lambda *_: "Add Rs 1,000 to Trial pump tooling")
    (row,) = exceptions._proposals(db)
    assert row.record_no == "Add Rs 1,000 to Trial pump tooling"
    assert row.link == "#/decisions?proposal=6"
    assert row.ref == "Proposal 6"


def test_a_saved_budget_adjustment_displays_the_cost_centre_master_name() -> None:
    db = Mock(spec=Session)
    db.execute.return_value.scalar.return_value = "Trial pump tooling"
    text = "Add Rs 1,000 to cost centre CC-TRY account 1410 for December"
    payload = {"from": {"cost_centre_code": "CC-TRY"}}
    assert budget_periods.adjustment_words(db, text, payload) == text.replace("CC-TRY", "Trial pump tooling")


def test_a_pending_request_names_the_department_beside_the_approval_step(monkeypatch: pytest.MonkeyPatch) -> None:
    def rows(_db: Session, sql: str, **_params: str) -> list[dict[str, object]]:
        assert "d.name as department" in sql and "join department d on d.code = r.department_code" in sql
        return [
            {
                "no": "PR-1",
                "step": 1,
                "steps": 1,
                "department": "Production",
                "total_value": None,
                "submitted_at": None,
                "requester": "Rahul",
            }
        ]

    monkeypatch.setattr(decisions, "rows", rows)
    with Session() as db:
        (row,) = decisions._request_approvals(db, "U01", date(2026, 12, 4), BusinessCalendar())
    assert row["detail"] == "step 1 of 1 · Production"


@pytest.mark.parametrize(("n", "phrase"), [(1, "This week · 1 invoice overdue"), (2, "This week · 2 invoices overdue")])
def test_the_to_pay_card_agrees_with_the_invoice_count(n: int, phrase: str, monkeypatch: pytest.MonkeyPatch) -> None:
    today = date(2026, 12, 4)
    monkeypatch.setattr(finance.settings, "value", lambda *_: "")  # no run day set
    monkeypatch.setattr(finance.settings, "number", lambda *_: Decimal(7))
    yesterday = {"pay_by": "2026-12-03", "net": "100.00"}
    with Session() as db:
        env = Env(db, TenantContext("apex", 1, "Finance"), today, BusinessCalendar())
        card = finance.pay_figure(env, [yesterday] * n, [])
    assert card["value"] == str(n) and card["sub"] == phrase


def test_the_payment_queue_says_due_today_only_on_the_due_date(monkeypatch: pytest.MonkeyPatch) -> None:
    today = date(2026, 12, 4)
    payments = [{"no": "PI-1", "due_date": today}, {"no": "PI-2", "due_date": date(2026, 12, 5)}]
    monkeypatch.setattr(runs, "due_invoices", lambda *_: payments)
    monkeypatch.setattr(workspace_api, "_rows", lambda *_, **__: [])
    with Session() as db:
        section = workspace_api._finance(db, today)[0]
    assert [row["sub"] for row in section["rows"]] == ["due today", "due 05 Dec"]
