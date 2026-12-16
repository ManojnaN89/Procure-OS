from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy.orm import Session

from p2p.approvals import budget
from p2p.formulas import boards
from p2p.formulas.calendar import IST, BusinessCalendar
from p2p.invoices import track
from p2p.platform import (
    board_api,
    control_tower,
    decisions,
    exceptions,
    permissions,
    plan_progress,
    plan_tracker,
    reference,
    routing,
    settings,
    trace_api,
    ui_api,
    workspace_api,
)
from p2p.platform.boards import buying, finance, manager, operations, supply
from p2p.platform.boards.common import (
    Env,
    Row,
    decision_rows,
    exception_rows,
    merged,
    ranked,
    section_rows,
)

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
        name="Bearing",
        item_code="BRG",
        qty=Decimal(10),
        received_qty=Decimal(0),
        short_closed_qty=Decimal(0),
        status="open",
        uom="nos",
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
    listed = ui_api._po_register_facts(order, now, lines, None, False, env.calendar)["delivery"]["risk"]
    # Then both identify the same lines, with separate overdue and promised-late reasons
    assert [row["line_no"] for row in risky] == [row["line_no"] for row in listed] == [1, 2]
    assert [row["reason"] for row in listed] == ["Overdue", "Delayed delivery"]
    assert supply.RISKS.endswith("purchase-orders?tab=late")


def test_sunday_is_included_in_the_to_pay_card_and_monday_is_outside(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(finance.settings, "value", lambda *_: "")  # no run day set
    monkeypatch.setattr(finance.settings, "number", lambda *_: Decimal(7))
    # Given approved invoices payable on Sunday and Monday, even if Monday has a discount
    rows = [
        {"pay_by": "2026-11-08", "net": "100.00", "discount": "0.00"},
        {"pay_by": "2026-11-09", "net": "900.00", "discount": "10.00"},
    ]
    # When the board builds the to-pay card (the company has set no run day)
    tile = finance.pay_figure(env, rows, [])
    # Then only Sunday's invoice is counted, as a plain count, and the card opens the Payments page's To pay tab
    assert tile["label"] == "Due for payment" and tile["value"] == "1"
    assert tile["href"] == "#/payments?view=to-pay"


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
    # Given two orders whose approval was never assigned to the Manager, and an unreadable invoice.
    monkeypatch.setattr(reference, "company_calendar", lambda _: env.calendar)
    monkeypatch.setattr(control_tower, "places_for", lambda *_: None)
    seven = control_tower.Item("PO-7", "PO-7", None, Decimal(0), date(2026, 10, 28), "#/purchase-orders/PO-7")
    eight = control_tower.Item("PO-8", "PO-8", None, Decimal(0), date(2026, 10, 27), "#/purchase-orders/PO-8")
    invoice = control_tower.Item("PI-8", "PI-8", None, Decimal(0), eight.since, "#/invoices/PI-8")
    cases = {"po_sent": [seven, eight], "awaiting_payment": [invoice]}
    monkeypatch.setattr(control_tower, "stage_items", lambda _, stage: cases.get(stage, []))
    monkeypatch.setattr(env.db, "execute", lambda *_: [("U-BUY", "Asha Shah")])
    monkeypatch.setattr(
        track.Reader,
        "grants",
        {"po.approve": [(None, None)], "invoice.view": [(None, None)], "track.view": [(None, None)]},
    )
    monkeypatch.setattr(track.Reader, "person", "U-MANAGER")
    monkeypatch.setattr(
        control_tower, "_rows", lambda *_, **kw: [{"no": number, "owner": "U-BUY"} for number in kw["nos"]]
    )
    # When the Manager opens the control tower list of cases stuck for more than the stuck days
    age = boards.STUCK_DAYS + 1
    result = workspace_api.control_tower_summary(env.db, env.ctx, min_age=age)
    # Then the PO link opens under the Manager's grant and the invoice has no unavailable link.
    assert len(result["rows"]) == 2
    assert [(row["id"], row["age_days"], row["link"]) for row in result["rows"]] == [
        ("PO-8", 8, "#/track/PO-8?view=document"),
        ("PI-8", 8, "#/track/PI-8?view=document"),
    ]
    assert (result["rows"][0]["owner"], result["rows"][0]["next_step"]) == (
        "Asha Shah",
        "Send the order or confirm it with the supplier",
    )


def test_manager_inbox_shows_a_legacy_budget_amount_and_matches_the_tiles_whole_rupees(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Given a budget proposal whose value was recorded only in its payload and a pending stock check.
    now = datetime(2026, 11, 6, 10, tzinfo=IST)
    monkeypatch.setattr(
        decisions,
        "rows",
        lambda *_args, **_kwargs: [
            {
                "action": "budget.adjust",
                "id": 1,
                "summary": "Add ₹1,000.00",
                "payload": {"amount": "1000.00"},
                "value": None,
                "asked_by": None,
                "created_at": now,
            },
        ],
    )
    # who may decide is tested with the proposals; here the person may
    monkeypatch.setattr(decisions.proposals, "may_decide", lambda *_: True)
    (budget,) = decisions._proposals(env.db, env.uid, TODAY, env.calendar)
    monkeypatch.setattr(
        decisions,
        "rows",
        lambda *_args, **_kwargs: [
            {"no": "SC-1", "mr_no": "MR-1", "order_no": "MO-1", "short": 1, "created_at": now},
        ],
    )
    (check,) = decisions._store_checks(env.db, TODAY, env.calendar)
    monkeypatch.setattr(settings, "number", lambda *_: Decimal(2))
    rows = [{"waiting": 0}, {"waiting": 0}, {"waiting": 3}]

    # When the Manager views the inbox and dashboard, then the amount, stock action and rupee precision agree.
    assert budget["value"] == "1000.00"
    assert check["kind_label"] == "Stock check to confirm" and "then confirm the check" in check["detail"]
    figure = manager.decisions_figure(env, rows)
    assert (
        figure["value"] == "3" and figure["sub"] == "Oldest 3 working days"
    )  # the count only; the amounts are in the list


def test_a_manager_reads_purchase_orders_only_at_the_granted_location(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    reader = track.Reader(env.db, env.uid)
    # the Manager reads orders through invoice.view at a location; approval rights alone do not open every order
    monkeypatch.setattr(track.Reader, "grants", {"invoice.view": [("CHAKAN", None)]})
    monkeypatch.setattr(reader, "scopes", lambda _, no: [("CHAKAN" if no == "PO-LOCAL" else "SANAND", None)])

    assert reader.can_read("po", "PO-LOCAL")
    assert not reader.can_read("po", "PO-REMOTE")


def test_the_budget_watch_list_uses_the_same_annual_holders_as_the_tile(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Given two annual budgets just below and right at the watch threshold
    below = {
        "holder": "CC-1",
        "centre": True,
        "name": "Stores",
        "owner": "Asha Shah",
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
    monkeypatch.setattr(reference, "company_calendar", lambda _: env.calendar)
    monkeypatch.setattr(budget, "warn_pct", lambda _: Decimal(90))
    # When the tile and its annual budget list are drawn
    tile = manager.budget_figure(env, [watched, below], manager.BUDGETS + "&watch=true")
    result = board_api.budget_use(env.db, env.ctx, watch=True)
    # Then the tile and destination include the same holder and usage
    assert tile["value"] == "1"
    assert [(row["holder"], row["percent"]) for row in result["rows"]] == [("CC-2", "90.00")]
    assert result["rows"][0]["owner"] == "Asha Shah"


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


def _order_line(no: str, due: date, **extra: Any) -> dict[str, Any]:
    return {
        "po_no": no, "line_no": 1, "item_code": "BRG", "description": "Bearing", "supplier": "Deccan", "owner": "Neha",
        "ship_to_location": "CHAKAN", "value": Decimal("1000.50"), "due": due, "promised_date": due, "need_by": due,
        "build_need_by": None, **extra,
    }  # fmt: skip


def test_the_escalated_deliveries_tile_counts_exactly_the_lines_its_list_shows(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Given a line 5 working days late, one only 1 day late, and one not yet due that holds up a build next week
    lines = [
        _order_line("PO-LATE", date(2026, 10, 30)),
        _order_line("PO-ONE-DAY", date(2026, 11, 5)),
        _order_line("PO-BUILD", date(2026, 11, 12), need_by=date(2026, 11, 10), build_need_by=date(2026, 11, 9)),
    ]
    monkeypatch.setattr(Env, "can", lambda self, *actions: True)
    monkeypatch.setattr(supply, "open_lines", lambda _env: lines)
    monkeypatch.setattr(supply, "visible_risks", supply.at_risk)
    monkeypatch.setattr(reference, "calendar_for_location", lambda _db, _place: env.calendar)  # CHAKAN: Mon-Fri
    # When the Manager's tile and its list (Reports, Team, Stuck, Escalated deliveries) are drawn
    tile = manager.escalated_figure(env, lines)
    rows = manager.escalated_rows(env)
    # Then they hold the same lines, the tile opens that list, and both count late days in working days
    assert tile["value"] == str(len(rows)) == "2"
    assert tile["href"] == "#/reports?report=team&team=stuck&stuck=escalated"
    assert [(r["po_no"], r["days_late"]) for r in rows] == [("PO-LATE", 5), ("PO-BUILD", 0)]
    assert tile["sub"] == "Longest 5 working days late"


def test_the_budgets_tile_counts_the_budgets_the_budgets_page_marks_near_or_over(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Given three annual budgets: one at 92.04% used (a waiting request included), one at 100%, one at 50%
    from p2p.approvals import budget_overview

    planned = [
        {
            "holder": "CC-1",
            "centre": True,
            "name": "Tooling",
            "budget": Decimal(10000),
            "owner": None,
            "plant_code": "P1",
        },
        {
            "holder": "CC-2",
            "centre": True,
            "name": "Packing",
            "budget": Decimal(1000),
            "owner": None,
            "plant_code": "P1",
        },
        {"holder": "CC-3", "centre": True, "name": "Admin", "budget": Decimal(1000), "owner": None, "plant_code": "P1"},
    ]
    use = {
        (True, "CC-1"): budget_overview.Use(Decimal(0), Decimal(9000), Decimal(0), Decimal("204")),
        (True, "CC-2"): budget_overview.Use(Decimal(1000), Decimal(0), Decimal(0), Decimal(0)),
        (True, "CC-3"): budget_overview.Use(Decimal(500), Decimal(0), Decimal(0), Decimal(0)),
    }
    monkeypatch.setattr(budget_overview, "usage", lambda _db, _today: use)
    monkeypatch.setattr(budget_overview, "_planned", lambda _db, _today: planned)
    monkeypatch.setattr(budget_overview, "_plants", lambda _db: {"P1": "Plant 1"})
    monkeypatch.setattr(manager, "_rows", lambda *_args, **_kwargs: planned)
    monkeypatch.setattr(budget, "warn_pct", lambda _db: Decimal(90))
    monkeypatch.setattr(budget, "basis", lambda _db: "month")  # the company's budget period (decision 12)
    # When the Manager's tile and the Budgets page are drawn
    tile = manager.budget_figure(env, manager.budgets(env))
    page = budget_overview.overview(env.db, TODAY)
    # Then the tile counts the rows the page marks near or over, and quotes the page's percentage
    marked = [r for r in page["rows"] if r["status"] in ("near", "over")]
    assert tile["value"] == str(len(marked)) == "2"
    assert tile["sub"] == f"Highest {max(Decimal(r['used_pct']) for r in marked)}% used" == "Highest 100.0% used"
    assert {r["holder"]: r["used_pct"] for r in page["rows"]}["CC-1"] == "92.0"


def test_an_award_waits_in_the_inbox_at_its_value_before_gst_as_its_decision_page_shows_it(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Given an award of ₹3,08,000.00 before GST (₹3,63,440.00 with it) waiting for the Manager
    now = datetime(2026, 11, 6, 10, tzinfo=IST)
    monkeypatch.setattr(
        decisions,
        "rows",
        lambda *_args, **_kwargs: [
            {"rfq_no": "RFQ-1", "value_taxable": Decimal("308000.00"), "proposed_at": now, "suppliers": "Shree Wires"},
        ],
    )
    # When the inbox lists it
    (award,) = decisions._awards(env.db, "U07", TODAY, env.calendar)
    # Then its value is the one the decision page, the award proposals and the approval band use
    assert award["value"] == "308000.00"
    assert award["supplier_name"] == "Shree Wires"
