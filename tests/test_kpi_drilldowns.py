from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from sqlalchemy.orm import Session

from p2p.formulas.calendar import IST, BusinessCalendar
from p2p.platform import (
    board_api,
    control_tower,
    exceptions,
    permissions,
    plan_progress,
    plan_tracker,
    reference,
    routing,
    trace_api,
    ui_api,
    workspace_api,
)
from p2p.platform.boards import buying, finance, manager, operations, supply
from p2p.platform.boards.common import Env, Row, decision_rows, exception_rows, merged, ranked, section_rows

TODAY = date(2026, 11, 6)


@pytest.fixture
def env() -> Env:
    return Env(Session(), routing.TenantContext("test", 1, "Buyer"), TODAY, BusinessCalendar.of())


def test_answered_suppliers_and_expired_reply_dates_open_the_compare_tab(env: Env) -> None:
    # Given one quote with a decline, one offer past its reply date, and one still waiting today
    first = {"quotes": 1, "asked": 2, "answered": 2, "due_date": TODAY, "first_expiry": None}
    expired = {**first, "answered": 1, "due_date": TODAY - timedelta(days=1)}
    waiting = {**first, "answered": 1}
    # When the Buyer looks at the tile
    tile = buying.award_figure(env, [first, expired, waiting])
    # Then only the first two count and the register opens on Compare
    assert tile["value"] == "2"
    assert tile["href"].endswith("?tab=compare")
    assert buying.orders_figure(env, [])["href"].endswith("?tab=answer")


def test_the_purchase_order_tab_exposes_each_risky_line_and_its_cause(env: Env) -> None:
    # Given an overdue line, a future promised-late line, and two lines that do not count
    needed = TODAY + timedelta(days=2)
    base: dict[str, Any] = dict(
        name="Bearing", qty=Decimal(10), received_qty=Decimal(0), short_closed_qty=Decimal(0), status="open", uom="nos"
    )
    lines = [
        dict(base, line_no=1, need_by=TODAY - timedelta(days=1), promised_date=None),
        dict(base, line_no=2, need_by=needed, promised_date=needed + timedelta(days=1)),
        dict(base, line_no=3, need_by=needed, promised_date=needed),
        dict(
            base, line_no=4, need_by=TODAY - timedelta(days=1), promised_date=None, status="received", received_qty=10
        ),
    ]
    # When the board and the PO register read the open lines
    open_lines = [dict(line, due=line["promised_date"] or line["need_by"]) for line in lines[:3]]
    risky = supply.at_risk(env, open_lines)
    now = datetime(2026, 11, 6, 12, tzinfo=IST)
    order = {"status": "acknowledged", "sent_at": now, "acknowledged_version": 1, "version": 1}
    listed = ui_api._po_register_facts(order, now, lines, None, False)["delivery"]["risk"]
    # Then both identify the same lines, with separate overdue and promised-late reasons
    assert [row["line_no"] for row in risky] == [row["line_no"] for row in listed] == [1, 2]
    assert [row["reason"] for row in listed] == ["Overdue", "Promised late"]
    assert supply.RISKS.endswith("purchase-orders?tab=late")


def test_sunday_is_included_in_the_payment_drilldown_and_monday_is_outside(env: Env) -> None:
    # Given approved invoices payable on Sunday and Monday, even if Monday has a discount
    rows = [
        {"pay_by": "2026-11-08", "net": "100.00", "discount": "0.00"},
        {"pay_by": "2026-11-09", "net": "900.00", "discount": "10.00"},
    ]
    # When the board builds the weekly tile
    tile = finance.pay_figure(env, rows)
    # Then only Sunday's invoice is counted and the link opens the same payment window
    assert tile["value"].startswith("1 ")
    assert parse_qs(urlsplit(tile["href"][1:]).query) == {
        "on": ["2026-11-06"],
        "window": ["2"],
        "filter": ["pay_by"],
    }


def test_stores_waiting_inside_the_horizon_match_the_tracker_card_and_lead_the_queue(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Given a build awaiting store confirmation, one outside the horizon, and one covered
    due = TODAY + timedelta(days=1)
    waiting = operations.Plan("MO-WAIT", "PLANT", due, True, "PUMP")
    waiting.add_part({"stage": "Confirm stock check", "no": "SC-01", "state": "waiting"})
    later = operations.Plan("MO-LATER", "PLANT", TODAY + timedelta(days=15), False, "PUMP")
    covered = operations.Plan("MO-READY", "PLANT", due, True, "PUMP")
    covered.add_part({"stage": "On order", "state": "done"})
    plans = [waiting, later, covered]
    monkeypatch.setattr(plan_tracker, "lines_and_cover", lambda *_a, **_kw: ([{"plan_no": p.no} for p in plans], plans))
    monkeypatch.setattr(
        plan_progress,
        "orders",
        lambda *_a, **_kw: [
            {"plan_no": p.no, "plant": p.location, "location_code": p.location, "status": "on_track"} for p in plans
        ],
    )
    monkeypatch.setattr(operations, "place_names", lambda _: {"PLANT": "Plant"})
    monkeypatch.setattr(Env, "may_read", lambda *_: True)
    monkeypatch.setattr(Env, "can", lambda _, *rights: rights == ("material.manage",))
    monkeypatch.setattr(
        operations,
        "_rows",
        lambda *_a: [
            {
                "no": "SC-01",
                "mr_no": "MR-01",
                "order_no": "MO-WAIT",
                "need_by": due,
                "created_at": datetime(2026, 11, 6, tzinfo=IST),
                "parts": 1,
                "set_aside": 0,
                "short": 1,
            }
        ],
    )
    # When the board and plan tracker draw the production risk
    tile = operations.at_risk_figure(env, plans)
    page = trace_api.plan_tracker_lines(env.db, env.ctx)
    queue = ranked(operations.own_rows(env, plans, [], []) + [Row("Other", tone="red", amount=Decimal(100))])
    # Then both count one build and the internal store check is the first red action
    assert tile["href"] == "#/plan-tracker?filter=risk"
    assert tile["value"] == str(page["cards"]["late_or_risk"]["value"]) == "1"
    assert [row["plan_no"] for row in page["lines"] if row["progress"]["production_risk"]] == ["MO-WAIT"]
    assert "1 part waiting for the store" in operations.headline(env, plans, [tile])
    assert waiting.on_way == 0
    assert (queue[0].record, queue[0].tone) == ("SC-01", "red")


def test_a_requester_without_plan_permission_gets_a_visibility_message(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Given a login with no plan rights
    monkeypatch.setattr(Env, "may_read", lambda *_: False)
    # When the plan headline is read
    headline = operations.headline(env, [], [])
    # Then it describes the role's visibility
    assert headline == "Production plan is not visible to your role."


def test_the_stuck_view_lists_only_the_eighth_working_day_and_older(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    # Given cases at seven and eight working days in one control tower stage
    monkeypatch.setattr(reference, "calendar_for", lambda _: env.calendar)
    seven = control_tower.Item("REQ-7", "REQ-7", None, Decimal(0), date(2026, 10, 28), "#/requisitions/REQ-7")
    eight = control_tower.Item("REQ-8", "REQ-8", None, Decimal(0), date(2026, 10, 27), "#/requisitions/REQ-8")
    monkeypatch.setattr(control_tower, "stage_items", lambda _, stage: [seven, eight] if stage == "sourcing" else [])
    monkeypatch.setattr(env.db, "execute", lambda *_: [("U-BUY", "Asha Shah")])
    monkeypatch.setattr(
        control_tower, "_rows", lambda *_, **kw: [{"no": number, "owner": "U-BUY"} for number in kw["nos"]]
    )
    # When the Manager opens the tile's control tower link
    tile = manager.stuck_figure([{"label": "Sourcing", "values": {"stuck": 1}}])
    age = int(parse_qs(urlsplit(tile["href"][1:]).query)["min_age"][0])
    result = workspace_api.control_tower_summary(env.db, env.ctx, min_age=age)
    # Then the list contains exactly the eighth-day case and its record link
    assert tile["value"] == "1"
    assert [(row["id"], row["age_days"], row["link"]) for row in result["rows"]] == [
        ("REQ-8", 8, "#/requisitions/REQ-8"),
    ]
    assert (result["rows"][0]["owner"], result["rows"][0]["next_step"]) == ("Asha Shah", "Choose a buying route")


def test_the_budget_watch_list_uses_the_same_annual_holders_as_the_tile(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Given two annual budgets just below and right at the watch threshold
    below = {
        "holder": "CC-1",
        "centre": True,
        "name": "Stores",
        "budget": Decimal(100),
        "used": Decimal("89.99"),
        "share": Decimal(".8999"),
        "tone": "",
    }
    watched = {
        **below,
        "holder": "CC-2",
        "name": "Purchasing",
        "used": Decimal(90),
        "share": Decimal(".9"),
        "tone": "amber",
    }
    monkeypatch.setattr(manager, "budgets", lambda _: [watched, below])
    monkeypatch.setattr(reference, "calendar_for", lambda _: env.calendar)
    # When the tile and its annual budget list are drawn
    tile = manager.budget_figure(env, [watched, below], manager.BUDGETS + "&watch=true")
    result = board_api.budget_use(env.db, env.ctx, watch=True)
    # Then the tile and destination include the same holder and usage
    assert tile["value"] == "1"
    assert [(row["holder"], row["percent"]) for row in result["rows"]] == [("CC-2", "90.00")]


def test_a_proposal_and_its_record_make_one_queue_row_with_a_specific_destination() -> None:
    # Given one RFQ decision, its proposal exception, a duplicate workspace row, and an excess receipt case
    decisions = decision_rows([{"kind": "rfq.send", "record": "proposal 7", "link": "#/rfqs/RFQ-01"}])
    cases = exception_rows(
        [
            {"kind": "proposal", "ref": "Proposal 7", "subject": "RFQ-01", "link": "#/decisions?proposal=7"},
            {"kind": "receipt_excess", "ref": "PO-02", "task_id": 8, "link": "#/exceptions"},
        ]
    )
    workspace = section_rows(
        [
            {
                "key": "rfq_sends",
                "title": "To send",
                "rows": [
                    {
                        "id": "7",
                        "label": "Send RFQ",
                        "proposal_id": 7,
                        "subject": "RFQ-01",
                        "link": "#/decisions?proposal=7",
                    },
                ],
            }
        ]
    )
    # When the board merges them with its more detailed RFQ row
    queue = merged([Row("Send RFQ", "RFQ-01", "#/rfqs/RFQ-01")], decisions, cases, workspace)
    # Then it keeps the RFQ and a link to the individual excess receipt case
    assert [row.record for row in queue] == ["RFQ-01", "PO-02"]
    assert queue[0].href == "#/rfqs/RFQ-01"
    assert "caseRef=PO-02" in queue[1].href and "taskId=8" in queue[1].href


def test_accounts_payable_can_see_a_release_waiting_for_the_manager_without_owning_it(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Given an invoice AP can view whose release is assigned to a named approver
    stuck = exceptions.Stuck(
        "invoice",
        "PI-01",
        "#/invoices/PI-01",
        "Price mismatch",
        "Purchase manager: Asha",
        "Approve release",
        TODAY,
        act="invoice.approve",
        see=("invoice.view",),
        people=frozenset({"MANAGER"}),
        waiting_for="Asha",
    )
    monkeypatch.setattr(exceptions, "collect", lambda *_: [stuck])
    monkeypatch.setattr(exceptions, "_case_fields", lambda *_: None)
    monkeypatch.setattr(exceptions, "org_code_of", lambda *_: "AP")
    monkeypatch.setattr(permissions, "granted", lambda *_: ["invoice.view", "invoice.match"])
    # When AP opens Exceptions or switches to their own work
    (row,) = exceptions.for_user(env.db, env.uid, TODAY, env.calendar)
    mine = exceptions.for_user(env.db, env.uid, TODAY, env.calendar, mine=True)
    # Then the manager's name and invoice are visible, with no release action assigned to AP
    assert row["next_step"] == "Waiting for Asha" and row["link"] == "#/invoices/PI-01"
    assert not row["mine"] and mine == []
