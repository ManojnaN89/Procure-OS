"""Version-bound release, the taxable boundary and dispatch under a pinned business clock."""

from datetime import timedelta
from decimal import Decimal

import pytest
from sqlalchemy import text
from test_autopilot_policy import NOW, TODAY
from test_orders import _logins
from test_orders import shop as shop
from test_sourcing import _price, _request
from test_sourcing import db as db
from test_sourcing import outbox as outbox

from p2p.agents import autopilot
from p2p.approvals import rules
from p2p.approvals import workflow as approval
from p2p.formulas.calendar import IST
from p2p.formulas.orders import line_amounts
from p2p.orders import autopilot_release, presentation
from p2p.platform import activity_api, sod, tasks
from p2p.platform import outbox as delivery
from p2p.sourcing.autopilot_buying import advance_buying

D = Decimal


@pytest.mark.parametrize(
    ("approver_role", "approved_by", "expected"),
    [("Manager", "manager-1", "human"), (None, "service:autopilot", "autopilot"), (None, None, None)],
)
def test_given_release_approval_evidence_when_shown_then_the_issue_credits_the_approver(
    approver_role: str | None, approved_by: str | None, expected: str | None
) -> None:
    assert (
        presentation.automatic_issue(
            {"human_approval_role": approver_role, "approved_by": approved_by, "touchless": False}
        )
        == expected
    )


@pytest.mark.parametrize(
    ("unit_price", "taxable", "total"),
    [("1000.0000", "50000.00", "59000.00"), ("1000.0002", "50000.01", "59000.01")],
)
def test_pure_line_rounding_reaches_the_taxable_limit_at_the_paisa(unit_price, taxable, total):
    # Given fifty locally supplied units at the specified price and 18 percent GST
    # When the order engine rounds taxable and splits GST between heads
    result = line_amounts(D("50"), D(unit_price), D("18"), "29", "29")
    # Then the taxable comparison sees the full paisa difference.
    assert result.taxable == D(taxable)
    assert (result.cgst, result.sgst, result.igst) == (D("4500.00"), D("4500.00"), D("0.00"))
    assert result.taxable + result.cgst + result.sgst + result.igst == D(total)


@pytest.mark.parametrize("elapsed,can_undo", [(7199, True), (7200, False), (7201, False)])
def test_pure_undo_expires_at_the_exact_boundary(monkeypatch, elapsed, can_undo):
    # Given a held internal draft with a two-hour window
    monkeypatch.setattr(autopilot_release, "_external", lambda *_: None)
    row = {
        "po_no": "PO-1",
        "version": 1,
        "state": "held",
        "case_keys": ["request:PR-1"],
        "drafted_at": NOW,
        "available_at": NOW + timedelta(hours=2),
        "policy_revision": 1,
        "external_at": None,
        "reason_code": None,
        "task_id": None,
    }
    # When the release is read around the deadline, then eligibility changes exactly at expiry.
    assert autopilot_release.present(None, row, NOW + timedelta(seconds=elapsed)).can_undo is can_undo


def _approved(shop, price="1000.0000", *, number="PR-AP-7"):
    """An approved request for a contract item, Autopilot on; nothing sourced yet."""
    shop.execute(text("update autopilot_policy_version set enabled = true where revision = 1"))
    shop.execute(text("update supplier set state_code = '29', gstin = '29AAAAA0000A1Z2' where code = 'S1'"))
    _price(shop, "S1", "A", price)
    request = _request(shop, number, [("A", "50", None, "C1")], status="draft", total="10000.00")
    shop.execute(text("insert into gl_account (code, name) values ('AP-GL', 'Materials')"))
    shop.execute(
        text(
            "insert into cost_centre (code, name, location_code, active) values ('AP-CC', 'Production', 'WH-BLR', true)"
        )
    )
    shop.execute(
        text(
            "insert into budget (cost_centre_code, gl_code, period, amount, version, policy) "
            "values ('AP-CC', 'AP-GL', :period, 100000, 1, 'block')"
        ),
        {"period": TODAY.strftime("%Y-%m")},
    )
    shop.execute(
        text(
            "update request_line set est_price = 1000, gl_code = 'AP-GL', cost_centre_code = 'AP-CC' where request_no = :n"
        ),
        {"n": request},
    )
    approval.submit(shop, shop.info["slug"], request, autopilot.ACTOR, today=TODAY)
    return request


def _draft(shop, price="1000.0000", *, number="PR-AP-7"):
    request = _approved(shop, price, number=number)
    progress = advance_buying(shop, shop.info["slug"], request, now=NOW, attempt_key=request)
    assert len(progress.po_nos) == 1, progress
    return progress.po_nos[0]


@pytest.mark.parametrize(("price", "state"), [("1000.0000", "held"), ("1000.0002", "awaiting_approval")])
def test_final_po_taxable_not_the_request_estimate_selects_the_path(shop, outbox, price, state):
    # Given an approved request and a contract price at or one paisa over the limit
    no = _draft(shop, price)
    # When the release and final amounts are read
    decision = autopilot_release.decision_view(shop, no, NOW)
    # Then the held and human routes differ at the final taxable boundary.
    assert decision["release"]["state"] == state
    assert decision["tier"] == "PO-01"
    assert decision["taxable"] == ("50000.00" if state == "held" else "50000.01")


@pytest.mark.parametrize(
    ("gross", "tier"),
    [("100000.00", "PO-01"), ("100000.01", "PO-02"), ("500000.00", "PO-02"), ("500000.01", "PO-03")],
)
def test_po_approval_tiers_split_on_the_paisa_of_the_gst_inclusive_total(shop, gross, tier):
    # Given the three Apex PO bands in the company's approval matrix
    shop.execute(
        text("""
        update approval_rule set
            min_value = case rule_code when 'PO-01' then 0 when 'PO-02' then 100000.01 else 500000.01 end,
            max_value = case rule_code when 'PO-01' then 100000 when 'PO-02' then 500000 else 999999999 end
        where document = 'po'
    """)
    )
    # When the workflow's approval rules are resolved on the final gross value
    band = rules.find_rule(shop, "po", D(gross), TODAY)
    # Then equality stays in the lower band and one paisa moves to the next.
    assert band.code == tier


def _last_paid_in_history(shop, no, price):
    """The old system's order for the item of this order, at its place, 30 days before."""
    shop.execute(
        text(
            "insert into order_history (po_no, line_no, item_code, location_code, ordered_on, qty, uom, unit_price) "
            "select 'OLD-ORDER-1', 1, l.item_code, p.ship_to_location, :on, l.qty, l.uom, :price "
            "from po p join po_line l on l.po_no = p.no where p.no = :n and l.line_no = 1"
        ),
        {"on": TODAY - timedelta(days=30), "price": price, "n": no},
    )
    shop.commit()


@pytest.mark.parametrize(
    ("last_paid", "state", "reason"),
    [
        ("800.0000", "stopped", "price_jump"),  # contract 25% above the last price paid
        ("826.4463", "stopped", "price_jump"),  # 21% above
        ("909.0910", "releasing", "undo_expired"),  # a hair inside the 10% check
        ("950.0000", "releasing", "undo_expired"),
        (None, "releasing", "undo_expired"),  # never bought: the estimate is the baseline, as before
    ],
)
def test_a_contract_price_is_checked_against_the_last_price_paid_not_the_estimate(
    shop, outbox, last_paid, state, reason
):
    # Given a held order at the contract price (its estimate is that price) and the old system's last price paid
    no = _draft(shop, "1000.0000")
    if last_paid:
        _last_paid_in_history(shop, no, last_paid)
    # When the hold ends and the Autopilot judges the price again
    result = autopilot_release.release_due(shop, shop.info["slug"], no, 1, now=NOW + timedelta(minutes=120))
    # Then a jump over price_check_pct stops it with the price reason; within it, the order goes on (its hold is over)
    assert (result.state, result.reason_code) == (state, reason)


def test_live_supplier_suspension_stops_at_the_release_boundary(shop, outbox):
    # Given a held order with a supplier that was active at draft
    no = _draft(shop)
    tenant = shop.info["slug"]
    before = NOW + timedelta(minutes=119, seconds=59)
    assert autopilot_release.release_due(shop, tenant, no, 1, now=before).state == "held"
    shop.execute(text("update supplier set status = 'inactive' where code = 'S1'"))
    shop.commit()
    # When release runs at the first eligible instant
    result = autopilot_release.release_due(shop, tenant, no, 1, now=NOW + timedelta(minutes=120))
    # Then an inactive supplier prevents either outbound channel from taking an intent.
    assert result.state == "stopped"
    assert (
        shop.execute(text("select count(*) from autopilot_buying_intent where po_no = :n"), {"n": no}).scalar_one() == 0
    )


def test_queued_po_notifies_the_buyer_once_with_the_dispatch_window(shop, outbox):
    # Given a buyer and an automatic order that passes the draft check
    buyer = _logins(shop)["buyer"]
    no = _draft(shop)

    # When the existing draft's release is looked up again
    autopilot_release.prepare_release(shop, shop.info["slug"], no, 1, now=NOW)

    # Then the buyer's bell contains one actionable dispatch notice.
    (notice,) = shop.execute(
        text(
            "select title, link from notification where user_id = :buyer and kind = 'autopilot_progress' and link = :link"
        ),
        {"buyer": buyer, "link": f"#/track/{no}"},
    ).all()
    assert notice.title.startswith(f"{no} goes to ")
    assert notice.title.endswith(" in 120 min (undo)")


def test_a_due_version_sends_once_and_the_same_intent_cannot_be_claimed_again(shop, outbox):
    # Given an active supplier and a held contract order at the limit
    no = _draft(shop)
    tenant = shop.info["slug"]
    due = NOW + timedelta(minutes=120)
    # When the release and its outbox job are both replayed
    result = autopilot_release.release_due(shop, tenant, no, 1, now=due)
    assert result.state == "releasing"
    message = shop.execute(
        text("select intent_ref from autopilot_buying_intent where channel = 'mail' and po_no = :n"), {"n": no}
    ).scalar_one()
    shop.rollback()
    assert delivery.deliver(shop, message, tenant, now=due) == "sent"
    assert delivery.deliver(shop, message, tenant, now=due) == "sent"
    # Then only one message was transmitted for that version.
    assert [m["message_id"] for m in outbox.sent].count(message) == 1
    assert autopilot_release.release_due(shop, tenant, no, 1, now=due).state == "sent"


def test_the_buyers_task_for_a_day_that_was_full_closes_when_the_order_goes_out(shop, outbox):
    # Given a held order that the day's limit stopped, with the task the stop made for the buyer
    no = _draft(shop)
    tenant = shop.info["slug"]
    buyer = _logins(shop)["buyer"]
    task = tasks.create_task(shop, tenant, kind="autopilot_stop", title=f"po.draft for {no}: limit reached", assignee=buyer,
                             sla_hours=8)  # fmt: skip
    shop.execute(
        text("update autopilot_po_release set reason_code = 'daily_cap', task_id = :t where po_no = :n"),
        {"t": task, "n": no},
    )
    shop.commit()
    # When the order's turn comes and the limit lets it through
    assert autopilot_release.release_due(shop, tenant, no, 1, now=NOW + timedelta(minutes=120)).state == "releasing"
    # Then nobody is left holding the task
    shop.rollback()
    assert shop.execute(text("select status from task where id = :t"), {"t": task}).scalar_one() == "done"


def test_buyer_undo_reopens_the_need_and_returns_the_same_task_on_replay(shop, outbox):
    # Given a held contract order with no transmission and a buyer
    buyer = _logins(shop)["buyer"]
    no = _draft(shop)
    actor = sod.user(buyer)
    # When the buyer undoes the order inside the window and repeats the same command
    result = autopilot_release.undo_release(
        shop, shop.info["slug"], no, 1, actor, "Need was withdrawn", now=NOW + timedelta(minutes=10)
    )
    repeat = autopilot_release.undo_release(
        shop, shop.info["slug"], no, 1, actor, "Need was withdrawn", now=NOW + timedelta(minutes=10)
    )
    # Then the order is cancelled and exactly one task identifies the undo.
    assert result == repeat
    assert result["status"] == "undone"
    assert shop.execute(text("select status from po where no = :n"), {"n": no}).scalar_one() == "cancelled"


def test_a_held_draft_says_when_the_system_issues_it_and_stops_saying_it_once_undone(shop, outbox):
    # Given a draft order in its timed hold and the buyer
    buyer = _logins(shop)["buyer"]
    no = _draft(shop)
    draft = {"kind": "po", "id": no, "status": "draft"}

    # When the page asks for the next step, and again after the buyer undoes the order
    team, action, _ = activity_api._handoff(shop, draft)
    autopilot_release.undo_release(
        shop, shop.info["slug"], no, 1, sod.user(buyer), "Need was withdrawn", now=NOW + timedelta(minutes=10)
    )
    after = activity_api._handoff(shop, {**draft, "status": "cancelled"})

    # Then it names the issue time in the business time zone, not "Prepare and submit"
    issue_at = (NOW + timedelta(minutes=120)).astimezone(IST)
    assert team == "Purchasing" and action.startswith(f"Issues automatically at {issue_at:%H:%M}")
    assert after[1] == "Cancelled"


@pytest.mark.parametrize(
    ("kind", "version", "label"),
    [("quotes", "category RAW", "Quotation (category RAW)"), ("quotes", 2, "Quotation v2"), ("budget", 3, "Budget v3")],
)
def test_pure_a_quotation_rule_that_names_its_source_has_no_version_letter(kind, version, label):
    # Given a policy decision's rule, then the label is the name and either its version or its source
    assert activity_api._policy_rule_label(kind, version) == label
