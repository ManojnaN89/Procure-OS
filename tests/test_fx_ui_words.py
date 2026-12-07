"""Screen wording and list fixes found by the demo audit: plain words, no raw codes, no row twice. No database needed."""

from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import pytest

from p2p.formulas.words import job_name, working_days_words
from p2p.platform.boards import admin, common, finance
from p2p.requests import request_page


def test_a_background_job_reads_in_words_and_an_unknown_one_is_made_readable() -> None:
    assert job_name("event_route") == "Route business events to people"
    assert job_name("autopilot_rfq_close") == "Close RFQs after their deadline"
    assert job_name("payment_run_lapse") == "Lapse payment runs nobody approved"
    assert job_name("some_new_job") == "Some new job"
    assert job_name(None) == "Background job"


@pytest.mark.parametrize(("days", "words"), [(0, "today"), (1, "1 working day"), (3, "3 working days")])
def test_how_long_something_waited_says_today_for_none(days: int, words: str) -> None:
    assert working_days_words(days) == words


def test_the_blocked_invoice_tile_says_oldest_today_not_zero_working_days() -> None:
    env: Any = SimpleNamespace()
    rows = [{"total": Decimal("1000"), "age": 0, "payment_block": "Price differs", "tone": ""}]
    assert finance.blocked_figure(env, rows)["sub"].startswith("oldest today · ")


def test_two_budget_changes_each_show_once_in_needs_you_now() -> None:
    # given two budget changes in the inbox, and the same two as cases in the exceptions list
    inbox = [
        {"kind": "budget.adjust", "kind_label": "Budget change", "record": "Budget change", "link": "#/decisions",
         "what": "Add Rs 1,000", "value": "1000.00", "proposal_id": 6, "since": "2026-12-04"},
        {"kind": "budget.adjust", "kind_label": "Budget change", "record": "Budget change", "link": "#/decisions",
         "what": "Move Rs 3,740", "value": "3740.00", "proposal_id": 7, "since": "2026-12-04"},
    ]  # fmt: skip
    cases = [
        {"kind": "proposal", "ref": f"Proposal {n}", "kind_title": "Decisions waiting", "title": "Decisions waiting",
         "link": f"#/decisions?proposal={n}", "since": "2026-12-04"}
        for n in (6, 7)
    ]  # fmt: skip
    # when the board merges the sources
    shown = common.merged(common.decision_rows(inbox), common.exception_rows(cases))
    # then each change is listed once, and the two are not taken for one
    assert [row.amount for row in shown] == [Decimal("1000.00"), Decimal("3740.00")]


def test_a_request_waiting_for_approval_names_the_company_rule_not_a_bare_code(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(request_page, "_band_floor", lambda *_: Decimal("50000"))
    head = {"status": "submitted", "total_value": "60000", "rule_code": "REQ-03", "rule_version": 2}
    step = {"status": "pending", "delegate_name": None, "approver_name": "Vikram Joshi", "designation": None,
            "role": "manager", "rule_code": "REQ-03", "rule_version": 2}  # fmt: skip
    shown: Any = request_page.waiting(None, head, [step], False, None)  # type: ignore[arg-type]
    assert "(company approval rule REQ-03 v2)" in shown["reason"]


def test_a_single_import_to_look_at_opens_its_own_rows_and_several_open_the_list() -> None:
    env: Any = SimpleNamespace(today=date(2026, 12, 7))
    one = {"title": "Demand import 5", "at": date(2026, 12, 6), "left_out": 3, "href": "#/demand?tab=loaded&import=5"}
    assert admin.imports_figure(env, [one])["href"] == "#/demand?tab=loaded&import=5"
    assert admin.imports_figure(env, [one, one])["href"] == admin.IMPORTS_HREF
    assert admin.imports_figure(env, [{**one, "href": ""}])["href"] == admin.IMPORTS_HREF
