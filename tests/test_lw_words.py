"""Words on screen that were stale or said two things (lane LW): plain functions, no database."""

from typing import Any

from p2p.agents import intake
from p2p.platform.boards import common
from p2p.requests import stock_check


def test_an_intake_reply_for_a_held_request_says_it_waits_for_a_person_and_why() -> None:
    assert intake._held_words("A similar open request may already cover this") == (
        "Your request is kept for a person to check. A similar open request may already cover this"
    )
    assert intake._held_words(None) == "Your request is kept for a person to check."


def test_a_changed_stock_check_says_what_happens_next_not_that_the_demand_is_gone() -> None:
    assert stock_check._after_change("SC-000017", False) == "Review SC-000017 before confirming."
    assert "on the Exceptions list for the planner" in stock_check._after_change(None, True)
    assert stock_check._after_change(None, False) == "Nothing is left to confirm."


def test_an_autopilot_stop_on_demand_is_named_by_the_document_it_came_from() -> None:
    # given the stop row of a demand line: its ref is the platform's line id, its record_no the ERP document
    case: dict[str, Any] = {
        "kind": "autopilot_stop", "ref": "1006", "record_no": "PR-ERP-9201", "kind_title": "Stopped by the Autopilot",
        "link": "#/exceptions", "since": "2026-12-15",
    }  # fmt: skip
    # when the board draws it, then the number is the document's
    (row,) = common.exception_rows([case])
    assert row.record == "PR-ERP-9201"
    # and a stop with no document keeps its own reference
    assert common.exception_rows([{**case, "record_no": None}])[0].record == "1006"
